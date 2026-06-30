from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .config import MscConfig
from .events import GatewayEvent
from .queue import JsonlEventQueue

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImageFile:
    rel: str
    data: bytes
    size: int
    sha256: str

    @property
    def signature(self) -> str:
        return f"{self.rel}|{self.size}|{self.sha256}"


class MscMonitor:
    def __init__(
        self,
        config: MscConfig,
        queue: JsonlEventQueue,
        device_id: str,
        *,
        defer_reads: Callable[[], bool] | None = None,
        before_host_detach: Callable[[], bool] | None = None,
        after_host_reattach: Callable[[], None] | None = None,
        after_copy: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.queue = queue
        self.device_id = device_id
        self.defer_reads = defer_reads
        self.before_host_detach = before_host_detach
        self.after_host_reattach = after_host_reattach
        self.after_copy = after_copy
        self.image_path = Path(config.image_path)
        self.mount_dir = Path(config.mount_dir)
        self.output_dir = Path(config.output_dir)
        self.state_dir = Path(config.state_dir)
        self.seen_db = self.state_dir / "seen.db"
        self.records_file = self.state_dir / "files.jsonl"
        self.last_mtime_file = self.state_dir / "last_mtime"
        self._stop = asyncio.Event()
        self._deferred_mtime = ""
        self._in_critical = False
        self._host_detached = False

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, object]:
        attr = self._mass_storage_file_attr()
        backing_file = ""
        if attr.exists():
            try:
                backing_file = attr.read_text(encoding="utf-8").strip()
            except OSError:
                backing_file = ""
        return {
            "enabled": self.config.enabled,
            "function": self.config.function,
            "image_path": str(self.image_path),
            "image_exists": self.image_path.exists(),
            "image_size": self.image_path.stat().st_size if self.image_path.exists() else 0,
            "backing_attr": str(attr),
            "backing_file": backing_file,
            "mount_dir": str(self.mount_dir),
            "mounted": self._is_mounted(),
            "detached": self._host_detached,
            "critical_section": self._in_critical,
            "read_method": getattr(self.config, "read_method", "fat_image"),
            "detach_before_read": self.config.detach_before_read,
            "upload_before_reattach": getattr(self.config, "upload_before_reattach", False),
            "output_dir": str(self.output_dir),
            "records_file": str(self.records_file),
            "records_count": self._records_count(),
        }

    async def run(self) -> None:
        if not self.config.enabled:
            LOGGER.info("msc monitor disabled")
            return

        self._prepare_dirs()
        await asyncio.to_thread(self._ensure_ready)
        LOGGER.info("msc monitor watching image: %s", self.image_path)

        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self._scan_if_changed)
            except Exception:
                LOGGER.exception("msc monitor cycle failed")
            await asyncio.sleep(self.config.poll_interval_seconds)

    async def scan_once(self) -> dict[str, object]:
        if not self.config.enabled:
            return {"ok": False, "error": "msc monitor disabled"}
        self._prepare_dirs()
        await asyncio.to_thread(self._ensure_ready)
        copied = await asyncio.to_thread(self._copy_new_files)
        if copied is None:
            return {"ok": False, "deferred": True, "error": "msc read deferred"}
        self._write_last_mtime(self._image_mtime())
        return {
            "ok": True,
            "copied": len(copied),
            "files": [str(path) for path in copied],
            "status": self.status(),
        }

    async def ensure_image(self, *, force: bool = False) -> dict[str, object]:
        if not self.config.enabled:
            return {"ok": False, "error": "msc monitor disabled"}
        self._prepare_dirs()
        return await asyncio.to_thread(self._ensure_image_sync, force)

    def _prepare_dirs(self) -> None:
        self.image_path.parent.mkdir(parents=True, exist_ok=True)
        self.mount_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.seen_db.touch(exist_ok=True)
        self.records_file.touch(exist_ok=True)

    def _ensure_ready(self) -> None:
        if not self.image_path.exists():
            self._create_image()
        self._ensure_backing_file()
        current_mtime = self._image_mtime()
        if current_mtime and not self._read_last_mtime() and self.config.init_baseline:
            self._write_last_mtime(current_mtime)
            LOGGER.info("msc init baseline mtime=%s", current_mtime)

    def _ensure_image_sync(self, force: bool = False) -> dict[str, object]:
        self._prepare_dirs()
        existed = self.image_path.exists()
        if existed and not force:
            self._ensure_backing_file()
            return {
                "ok": True,
                "created": False,
                "force": False,
                "image_path": str(self.image_path),
                "status": self.status(),
            }

        detached = False
        callback_active = False
        if self.config.manage_backing_file:
            if self.before_host_detach:
                try:
                    if not self.before_host_detach():
                        return {
                            "ok": False,
                            "deferred": True,
                            "error": "msc image creation deferred",
                            "status": self.status(),
                        }
                    callback_active = True
                except Exception as exc:
                    LOGGER.exception("msc before_host_detach callback failed")
                    return {"ok": False, "error": str(exc), "status": self.status()}
            self._in_critical = True

        try:
            if self.config.manage_backing_file:
                self._detach_mass_storage_file()
                detached = True
                self._host_detached = True
                self.queue.put(
                    GatewayEvent(
                        type="msc.host_detached",
                        device_id=self.device_id,
                        payload={"image_path": str(self.image_path), "function": self.config.function},
                    )
                )
            self._create_image()
            current_mtime = self._image_mtime()
            if current_mtime:
                self._write_last_mtime(current_mtime)
            self.queue.put(
                GatewayEvent(
                    type="msc.image_created",
                    device_id=self.device_id,
                    payload={
                        "image_path": str(self.image_path),
                        "bytes": self.image_path.stat().st_size,
                        "force": force,
                    },
                )
            )
            return {
                "ok": True,
                "created": True,
                "force": force,
                "image_path": str(self.image_path),
                "image_size": self.image_path.stat().st_size,
                "status": self.status(),
            }
        finally:
            if detached:
                self._attach_mass_storage_file()
                self._host_detached = False
                self.queue.put(
                    GatewayEvent(
                        type="msc.host_reattached",
                        device_id=self.device_id,
                        payload={"image_path": str(self.image_path), "function": self.config.function},
                    )
                )
            if callback_active and self.after_host_reattach:
                try:
                    self.after_host_reattach()
                except Exception:
                    LOGGER.exception("msc after_host_reattach callback failed")
            self._in_critical = False

    def _create_image(self) -> None:
        size_mb = max(8, self.config.image_size_mb)
        self.image_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.image_path.with_suffix(self.image_path.suffix + ".tmp")
        if temp_path.exists():
            temp_path.unlink()
        LOGGER.info("create msc image: %s size=%sMiB", self.image_path, size_mb)
        if shutil.which("mkfs.vfat"):
            try:
                self._create_image_with_mkfs(temp_path, size_mb)
                temp_path.replace(self.image_path)
                return
            except Exception:
                LOGGER.exception("mkfs.vfat image creation failed; falling back to built-in FAT16 formatter")
                if temp_path.exists():
                    temp_path.unlink()
        self._create_fat16_image(temp_path, size_mb)
        temp_path.replace(self.image_path)

    def _create_image_with_mkfs(self, temp_path: Path, size_mb: int) -> None:
        subprocess.run(
            ["dd", "if=/dev/zero", f"of={temp_path}", "bs=1M", f"count={size_mb}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        subprocess.run(
            ["mkfs.vfat", "-n", self.config.label[:11], str(temp_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )

    def _create_fat16_image(self, temp_path: Path, size_mb: int) -> None:
        total_sectors = size_mb * 1024 * 1024 // 512
        reserved = 1
        num_fats = 2
        root_entries = 512
        root_dir_sectors = ((root_entries * 32) + 511) // 512
        sectors_per_cluster, sectors_per_fat, cluster_count = self._fat16_layout(
            total_sectors,
            reserved,
            num_fats,
            root_dir_sectors,
        )
        label = self._fat_label()
        boot = bytearray(512)
        boot[0:3] = b"\xeb\x3c\x90"
        boot[3:11] = b"MSDOS5.0"
        boot[11:13] = (512).to_bytes(2, "little")
        boot[13] = sectors_per_cluster
        boot[14:16] = reserved.to_bytes(2, "little")
        boot[16] = num_fats
        boot[17:19] = root_entries.to_bytes(2, "little")
        if total_sectors <= 0xFFFF:
            boot[19:21] = total_sectors.to_bytes(2, "little")
        else:
            boot[19:21] = (0).to_bytes(2, "little")
            boot[32:36] = total_sectors.to_bytes(4, "little")
        boot[21] = 0xF8
        boot[22:24] = sectors_per_fat.to_bytes(2, "little")
        boot[24:26] = (63).to_bytes(2, "little")
        boot[26:28] = (255).to_bytes(2, "little")
        boot[36] = 0x80
        boot[38] = 0x29
        boot[39:43] = (int(time.time()) & 0xFFFFFFFF).to_bytes(4, "little")
        boot[43:54] = label
        boot[54:62] = b"FAT16   "
        boot[510:512] = b"\x55\xaa"

        fat = bytearray(sectors_per_fat * 512)
        fat[0:4] = b"\xf8\xff\xff\xff"
        root = bytearray(root_dir_sectors * 512)
        root[0:11] = label
        root[11] = 0x08

        with temp_path.open("wb") as handle:
            handle.truncate(total_sectors * 512)
            handle.seek(0)
            handle.write(boot)
            handle.seek(reserved * 512)
            for index in range(num_fats):
                handle.seek((reserved + index * sectors_per_fat) * 512)
                handle.write(fat)
            root_offset = (reserved + num_fats * sectors_per_fat) * 512
            handle.seek(root_offset)
            handle.write(root)
        LOGGER.info(
            "built-in FAT16 image created path=%s size=%sMiB spc=%s spf=%s clusters=%s",
            temp_path,
            size_mb,
            sectors_per_cluster,
            sectors_per_fat,
            cluster_count,
        )

    def _fat16_layout(
        self,
        total_sectors: int,
        reserved: int,
        num_fats: int,
        root_dir_sectors: int,
    ) -> tuple[int, int, int]:
        for sectors_per_cluster in (1, 2, 4, 8, 16, 32, 64):
            sectors_per_fat = 1
            while True:
                data_sectors = total_sectors - reserved - root_dir_sectors - num_fats * sectors_per_fat
                cluster_count = data_sectors // sectors_per_cluster
                next_sectors_per_fat = ((cluster_count + 2) * 2 + 511) // 512
                if next_sectors_per_fat == sectors_per_fat:
                    break
                sectors_per_fat = next_sectors_per_fat
            if 4085 <= cluster_count < 65525:
                return sectors_per_cluster, sectors_per_fat, cluster_count
        raise ValueError(f"image size cannot be formatted as FAT16: sectors={total_sectors}")

    def _fat_label(self) -> bytes:
        label = "".join(ch for ch in self.config.label.upper() if ch.isalnum() or ch in " $%'-_@~`!(){}^#&")
        return label.encode("ascii", errors="ignore")[:11].ljust(11, b" ")

    def _ensure_backing_file(self) -> None:
        if not self.config.manage_backing_file:
            return
        attr = self._mass_storage_file_attr()
        if not attr.exists():
            LOGGER.warning("mass storage file attr missing: %s", attr)
            return
        try:
            current = attr.read_text(encoding="utf-8").strip()
        except OSError:
            LOGGER.exception("failed to read mass storage file attr: %s", attr)
            return
        if current == str(self.image_path):
            return
        if current:
            LOGGER.warning("mass storage already uses another image: %s", current)
            return
        try:
            attr.write_text(str(self.image_path), encoding="utf-8")
            LOGGER.info("mass storage backing file attached: %s", self.image_path)
        except OSError:
            LOGGER.exception("failed to attach mass storage backing file: %s", attr)

    def _scan_if_changed(self) -> None:
        if not self.image_path.exists():
            return
        current_mtime = self._image_mtime()
        previous_mtime = self._read_last_mtime()
        if not current_mtime or current_mtime == previous_mtime:
            return
        if self._defer_read(current_mtime, "mtime changed"):
            return
        stable_mtime = self._wait_host_quiet(current_mtime)
        if not stable_mtime:
            return
        if self._defer_read(stable_mtime, "host quiet"):
            return
        copied = self._copy_new_files()
        if copied is None:
            return
        self._write_last_mtime(self._image_mtime() or stable_mtime)
        if copied:
            LOGGER.info("msc copied %d new PDF file(s)", len(copied))

    def _wait_host_quiet(self, first_mtime: str) -> str:
        last_mtime = first_mtime
        quiet_started = time.monotonic()
        while not self._stop.is_set():
            time.sleep(max(0, self.config.stable_seconds))
            current_mtime = self._image_mtime()
            if not current_mtime:
                return ""
            if current_mtime != last_mtime:
                LOGGER.info("msc host still writing old=%s new=%s", last_mtime, current_mtime)
                last_mtime = current_mtime
                quiet_started = time.monotonic()
                continue
            if time.monotonic() - quiet_started >= self.config.quiet_seconds:
                return current_mtime
        return ""

    def _defer_read(self, mtime: str, stage: str) -> bool:
        if not self.defer_reads:
            self._deferred_mtime = ""
            return False
        try:
            deferred = bool(self.defer_reads())
        except Exception:
            LOGGER.exception("msc defer predicate failed")
            deferred = False
        if not deferred:
            self._deferred_mtime = ""
            return False
        if self._deferred_mtime != mtime:
            LOGGER.info("msc read deferred during hid input stage=%s mtime=%s", stage, mtime)
            self._deferred_mtime = mtime
        return True

    def _copy_new_files(self) -> list[Path] | None:
        if self._defer_read(self._image_mtime(), "before copy"):
            return None
        if self.config.detach_before_read:
            if not self._has_unseen_pdf_files():
                LOGGER.info("msc image changed but no unseen PDF files were found; skip host detach")
                return []
            return self._copy_new_files_detached()
        return self._copy_new_files_from_image()

    def _copy_new_files_detached(self) -> list[Path] | None:
        if self._defer_read(self._image_mtime(), "before host detach"):
            return None
        if self.before_host_detach:
            try:
                if not self.before_host_detach():
                    LOGGER.info("msc host detach skipped by callback")
                    return None
            except Exception:
                LOGGER.exception("msc before_host_detach callback failed")
                return None
        self._in_critical = True
        copied: list[Path] = []
        upload_after_reattach = False
        try:
            self._detach_mass_storage_file()
            self._host_detached = True
            self.queue.put(
                GatewayEvent(
                    type="msc.host_detached",
                    device_id=self.device_id,
                    payload={"image_path": str(self.image_path), "function": self.config.function},
                )
            )
            copied = self._copy_new_files_from_image()
            upload_before_reattach = bool(getattr(self.config, "upload_before_reattach", False))
            if copied and self.after_copy and upload_before_reattach:
                try:
                    self.after_copy()
                except Exception:
                    LOGGER.exception("msc after_copy callback failed")
            upload_after_reattach = bool(copied and self.after_copy and not upload_before_reattach)
            return copied
        finally:
            self._attach_mass_storage_file()
            self._host_detached = False
            self.queue.put(
                GatewayEvent(
                    type="msc.host_reattached",
                    device_id=self.device_id,
                    payload={"image_path": str(self.image_path), "function": self.config.function},
                )
            )
            if self.after_host_reattach:
                try:
                    self.after_host_reattach()
                except Exception:
                    LOGGER.exception("msc after_host_reattach callback failed")
            self._in_critical = False
            if upload_after_reattach and self.after_copy:
                try:
                    self.after_copy()
                except Exception:
                    LOGGER.exception("msc after_copy callback failed")

    def _copy_new_files_from_image(self) -> list[Path]:
        read_method = str(getattr(self.config, "read_method", "fat_image"))
        if read_method != "fat_image":
            raise ValueError(f"unsupported msc read_method: {read_method}")
        copied: list[Path] = []
        records = self._load_records()
        for image_file in self._iter_image_pdf_files():
            signature = image_file.signature
            if signature in records:
                continue
            target = self._write_image_file(image_file)
            copied.append(target)
            records.add(signature)
            self._append_record(
                {
                    "rel": image_file.rel,
                    "size": image_file.size,
                    "sha256": image_file.sha256,
                    "signature": signature,
                },
                target,
            )
            self.queue.put(
                GatewayEvent(
                    type="msc.file_copied",
                    device_id=self.device_id,
                    payload={"source": image_file.rel, "path": str(target), "bytes": target.stat().st_size},
                )
            )
        return copied

    def _has_unseen_pdf_files(self) -> bool:
        try:
            records = self._load_records()
            return any(image_file.signature not in records for image_file in self._iter_image_pdf_files())
        except Exception:
            LOGGER.exception("msc preflight scan failed; falling back to detached read")
            return True

    def _iter_image_pdf_files(self) -> list[ImageFile]:
        reader = FatImageReader(self.image_path)
        files: list[ImageFile] = []
        ignore = set(self.config.ignore_names)
        for rel, data in reader.iter_files():
            rel_parts = tuple(part for part in rel.split("/") if part)
            if any(part in ignore for part in rel_parts):
                continue
            if not self.config.copy_recursive and len(rel_parts) > 1:
                continue
            name = rel_parts[-1] if rel_parts else rel
            if name.startswith("~$"):
                continue
            if not name.lower().endswith(".pdf"):
                continue
            digest = hashlib.sha256(data).hexdigest()
            files.append(ImageFile(rel=rel, data=data, size=len(data), sha256=digest))
        return sorted(files, key=lambda item: item.rel.casefold())

    def _write_image_file(self, image_file: ImageFile) -> Path:
        target = self.output_dir / image_file.rel
        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            target = target.with_name(f"{target.stem}_{stamp}{target.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(image_file.data)
        LOGGER.info("msc file copied: %s -> %s", image_file.rel, target)
        return target

    def _load_records(self) -> set[str]:
        records = {
            line.strip()
            for line in self.seen_db.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        for line in self.records_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            signature = str(item.get("signature", "")).strip()
            if signature:
                records.add(signature)
        return records

    def _append_record(self, info: dict[str, object], target: Path) -> None:
        signature = str(info["signature"])
        with self.seen_db.open("a", encoding="utf-8") as handle:
            handle.write(signature + "\n")
        record = {
            **info,
            "copied_to": str(target),
            "copied_at": datetime.now().isoformat(timespec="seconds"),
        }
        with self.records_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _image_mtime(self) -> str:
        try:
            return str(self.image_path.stat().st_mtime_ns)
        except FileNotFoundError:
            return ""

    def _read_last_mtime(self) -> str:
        try:
            return self.last_mtime_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""

    def _write_last_mtime(self, value: str) -> None:
        self.last_mtime_file.write_text(value, encoding="utf-8")

    def _mass_storage_file_attr(self) -> Path:
        return (
            Path(self.config.gadget_dir)
            / "functions"
            / self.config.function
            / "lun.0"
            / "file"
        )

    def _detach_mass_storage_file(self) -> None:
        attr = self._mass_storage_file_attr()
        if attr.exists():
            try:
                forced_eject = attr.parent / "forced_eject"
                if forced_eject.exists():
                    forced_eject.write_text("1", encoding="utf-8")
                    time.sleep(0.2)
                attr.write_text("", encoding="utf-8")
                time.sleep(0.3)
            except OSError:
                LOGGER.exception("failed to detach msc backing file")

    def _attach_mass_storage_file(self) -> None:
        attr = self._mass_storage_file_attr()
        if attr.exists():
            try:
                attr.write_text(str(self.image_path), encoding="utf-8")
            except OSError:
                LOGGER.exception("failed to attach msc backing file")

    def _mount_image_ro(self) -> None:
        if self._is_mounted():
            return
        subprocess.run(["mount", "-o", "loop,ro", str(self.image_path), str(self.mount_dir)], check=True)

    def _umount_image(self) -> None:
        if self._is_mounted():
            subprocess.run(["umount", str(self.mount_dir)], check=False)

    def _is_mounted(self) -> bool:
        mount_dir = str(self.mount_dir)
        try:
            with Path("/proc/mounts").open("r", encoding="utf-8") as handle:
                return any(line.split()[1] == mount_dir for line in handle if line.split())
        except FileNotFoundError:
            return False

    def _records_count(self) -> int:
        try:
            with self.records_file.open("r", encoding="utf-8", errors="replace") as handle:
                return sum(1 for _ in handle)
        except FileNotFoundError:
            return 0


class FatImageReader:
    def __init__(self, image_path: Path) -> None:
        self.image_path = image_path
        self._data = image_path.read_bytes()
        self.bps = self._u16(11)
        self.spc = self._u8(13)
        self.reserved = self._u16(14)
        self.num_fats = self._u8(16)
        self.root_entries = self._u16(17)
        total16 = self._u16(19)
        self.total_sectors = total16 if total16 else self._u32(32)
        spf16 = self._u16(22)
        self.sectors_per_fat = spf16 if spf16 else self._u32(36)
        self.root_dir_sectors = ((self.root_entries * 32) + (self.bps - 1)) // self.bps
        self.first_data_sector = self.reserved + self.num_fats * self.sectors_per_fat + self.root_dir_sectors
        data_sectors = self.total_sectors - self.first_data_sector
        self.cluster_count = data_sectors // self.spc if self.spc else 0
        if self.cluster_count < 4085:
            self.fat_type = "FAT12"
        elif self.cluster_count < 65525:
            self.fat_type = "FAT16"
        else:
            self.fat_type = "FAT32"
        self.root_cluster = self._u32(44) if self.fat_type == "FAT32" else 0
        self.fat_offset = self.reserved * self.bps

    def iter_files(self) -> list[tuple[str, bytes]]:
        if self.fat_type == "FAT32":
            root = self._read_chain(self.root_cluster)
        else:
            root_offset = (self.reserved + self.num_fats * self.sectors_per_fat) * self.bps
            root_size = self.root_dir_sectors * self.bps
            root = self._slice(root_offset, root_size)
        return self._iter_dir(root, "")

    def _iter_dir(self, data: bytes, prefix: str) -> list[tuple[str, bytes]]:
        result: list[tuple[str, bytes]] = []
        lfn_parts: list[str] = []
        for offset in range(0, len(data), 32):
            entry = data[offset : offset + 32]
            if len(entry) < 32:
                break
            first = entry[0]
            if first == 0x00:
                break
            if first == 0xE5:
                lfn_parts = []
                continue
            attr = entry[11]
            if attr == 0x0F:
                lfn_parts.append(self._lfn_text(entry))
                continue
            if attr & 0x08:
                lfn_parts = []
                continue
            name = "".join(reversed(lfn_parts)).strip() if lfn_parts else self._short_name(entry)
            lfn_parts = []
            if not name or name in (".", ".."):
                continue
            first_cluster = (self._entry_u16(entry, 20) << 16) | self._entry_u16(entry, 26)
            size = self._entry_u32(entry, 28)
            rel = f"{prefix}/{name}" if prefix else name
            if attr & 0x10:
                if first_cluster >= 2:
                    result.extend(self._iter_dir(self._read_chain(first_cluster), rel))
                continue
            if first_cluster < 2 and size:
                continue
            content = self._read_chain(first_cluster, size) if size else b""
            result.append((rel, content[:size]))
        return result

    def _read_chain(self, start_cluster: int, max_bytes: int | None = None) -> bytes:
        if start_cluster < 2:
            return b""
        chunks = []
        cluster = start_cluster
        seen: set[int] = set()
        remaining = max_bytes
        while cluster >= 2 and cluster not in seen:
            seen.add(cluster)
            chunk = self._read_cluster(cluster)
            if remaining is not None:
                if remaining <= 0:
                    break
                chunks.append(chunk[:remaining])
                remaining -= len(chunk)
            else:
                chunks.append(chunk)
            next_cluster = self._fat_next(cluster)
            if self._is_eof(next_cluster) or next_cluster == 0:
                break
            cluster = next_cluster
        return b"".join(chunks)

    def _read_cluster(self, cluster: int) -> bytes:
        first_sector = self.first_data_sector + (cluster - 2) * self.spc
        offset = first_sector * self.bps
        return self._slice(offset, self.spc * self.bps)

    def _fat_next(self, cluster: int) -> int:
        if self.fat_type == "FAT12":
            offset = self.fat_offset + cluster + cluster // 2
            value = self._u16(offset)
            if cluster & 1:
                return value >> 4
            return value & 0x0FFF
        if self.fat_type == "FAT16":
            return self._u16(self.fat_offset + cluster * 2)
        return self._u32(self.fat_offset + cluster * 4) & 0x0FFFFFFF

    def _is_eof(self, value: int) -> bool:
        if self.fat_type == "FAT12":
            return value >= 0x0FF8
        if self.fat_type == "FAT16":
            return value >= 0xFFF8
        return value >= 0x0FFFFFF8

    def _short_name(self, entry: bytes) -> str:
        raw_name = entry[0:8].decode("cp437", errors="replace").strip()
        raw_ext = entry[8:11].decode("cp437", errors="replace").strip()
        if raw_ext:
            return f"{raw_name}.{raw_ext}"
        return raw_name

    def _lfn_text(self, entry: bytes) -> str:
        chunks = entry[1:11] + entry[14:26] + entry[28:32]
        chars = []
        for index in range(0, len(chunks), 2):
            value = int.from_bytes(chunks[index : index + 2], "little")
            if value in (0x0000, 0xFFFF):
                continue
            chars.append(chr(value))
        return "".join(chars)

    def _slice(self, offset: int, size: int) -> bytes:
        return self._data[offset : offset + size]

    def _u8(self, offset: int) -> int:
        return self._data[offset]

    def _u16(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 2), "little")

    def _u32(self, offset: int) -> int:
        return int.from_bytes(self._slice(offset, 4), "little")

    def _entry_u16(self, entry: bytes, offset: int) -> int:
        return int.from_bytes(entry[offset : offset + 2], "little")

    def _entry_u32(self, entry: bytes, offset: int) -> int:
        return int.from_bytes(entry[offset : offset + 4], "little")
