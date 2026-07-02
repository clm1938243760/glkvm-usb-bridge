from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DeviceConfig:
    id: str
    location: str
    type: str


@dataclass(frozen=True)
class LocalApiConfig:
    enabled: bool
    host: str
    port: int


@dataclass(frozen=True)
class StorageConfig:
    event_log_path: str


@dataclass(frozen=True)
class PatientApiConfig:
    enabled: bool
    endpoint: str
    timeout_seconds: int
    user_agent: str
    raw_dir: str


@dataclass(frozen=True)
class GlkvmApiConfig:
    enabled: bool
    base_url: str
    username: str
    password: str
    timeout_seconds: int
    verify_tls: bool
    mouse_output: str


@dataclass(frozen=True)
class HidConfig:
    enabled: bool
    keyboard_device: str
    mouse_device: str
    mouse_mode: str
    screen_width: int
    screen_height: int
    action_delay_ms: int
    start_delay_ms: int
    non_ascii_mode: str
    powershell_wait_ms: int
    non_ascii_focus_clicks: int
    non_ascii_focus_click_interval_ms: int
    ensure_caps_lock: bool
    caps_lock_wait_ms: int
    template_path: str


@dataclass(frozen=True)
class WorkflowConfig:
    patient_code_min_length: int
    selection_timeout_seconds: int


@dataclass(frozen=True)
class ProfilePostSaveConfirmConfig:
    enabled: bool
    after_event_index: int
    after_event_text: str
    click_x: int
    click_y: int
    click_wait_ms: int
    wait_key: str
    display_state: str
    display_title: str
    display_detail: str


@dataclass(frozen=True)
class ProfileConfig:
    id: str
    display_name: str
    device_type_aliases: list[str]
    template_path: str
    enabled: bool
    post_save_confirm: ProfilePostSaveConfirmConfig


@dataclass(frozen=True)
class ProfilesConfig:
    enabled: bool
    active: str
    items: list[ProfileConfig]


@dataclass(frozen=True)
class ScreenshotConfig:
    enabled: bool
    endpoint: str
    timeout_seconds: int
    verify_tls: bool
    output_dir: str


@dataclass(frozen=True)
class DisplayConfig:
    enabled: bool
    framebuffer: str
    width: int
    height: int
    rotation: int
    ip_address: str
    font_regular: str
    font_medium: str
    vendor_service: str
    vendor_pidfile: str
    startup_seconds: float
    result_seconds: float
    large_font: bool
    show_ip: bool
    show_profile: bool


@dataclass(frozen=True)
class ScannerConfig:
    enabled: bool
    event_device: str
    min_length: int
    terminator_keys: list[str]
    name_contains: str
    vendor_id: int | None
    product_id: int | None
    reconnect_seconds: float
    max_inter_key_ms: int
    exclusive_grab: bool


@dataclass(frozen=True)
class ButtonsConfig:
    enabled: bool
    event_device: str
    name_contains: str
    vendor_id: int | None
    product_id: int | None
    next_key: str
    confirm_key: str
    reconnect_seconds: float
    debounce_ms: int
    exclusive_grab: bool


@dataclass(frozen=True)
class MscConfig:
    enabled: bool
    gadget_dir: str
    functions: list[str]
    function: str
    image_path: str
    image_size_mb: int
    label: str
    mount_dir: str
    output_dir: str
    state_dir: str
    poll_interval_seconds: int
    stable_seconds: int
    quiet_seconds: int
    init_baseline: bool
    copy_recursive: bool
    ignore_names: list[str]
    detach_before_read: bool
    manage_backing_file: bool
    read_method: str
    upload_before_reattach: bool


@dataclass(frozen=True)
class ReportPdfConfig:
    enabled: bool
    output_dir: str


@dataclass(frozen=True)
class ReportUploadConfig:
    enabled: bool
    endpoint: str
    report_info_path: str
    state_dir: str
    poll_interval_seconds: int
    timeout_seconds: int
    retry_interval_seconds: int
    max_attempts: int
    init_baseline: bool


@dataclass(frozen=True)
class LoggingConfig:
    level: str


@dataclass(frozen=True)
class AppConfig:
    device: DeviceConfig
    local_api: LocalApiConfig
    storage: StorageConfig
    patient_api: PatientApiConfig
    glkvm_api: GlkvmApiConfig
    hid: HidConfig
    workflow: WorkflowConfig
    profiles: ProfilesConfig
    screenshot: ScreenshotConfig
    display: DisplayConfig
    scanner: ScannerConfig
    buttons: ButtonsConfig
    msc: MscConfig
    report_pdf: ReportPdfConfig
    report_upload: ReportUploadConfig
    logging: LoggingConfig


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"invalid config section: {name}")
    return value


def load_config(path: str | Path) -> AppConfig:
    import yaml

    config_path = Path(path)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("config root must be a mapping")

    device = _section(raw, "device")
    local_api = _section(raw, "local_api")
    storage = _section(raw, "storage")
    patient_api = _section(raw, "patient_api")
    glkvm_api = _section(raw, "glkvm_api")
    hid = _section(raw, "hid")
    workflow = _section(raw, "workflow")
    profiles = _section(raw, "profiles")
    if raw.get("active_profile") not in (None, "") and "active" not in profiles:
        profiles = dict(profiles)
        profiles["active"] = raw.get("active_profile")
    screenshot = _section(raw, "screenshot")
    display = _section(raw, "display")
    scanner = _section(raw, "scanner")
    buttons = _section(raw, "buttons")
    msc = _section(raw, "msc")
    report_pdf = _section(raw, "report_pdf")
    report_upload = _section(raw, "report_upload")
    logging = _section(raw, "logging")

    hid_config = HidConfig(
        enabled=bool(hid.get("enabled", True)),
        keyboard_device=str(hid.get("keyboard_device", "/dev/hidg0")),
        mouse_device=str(hid.get("mouse_device", "/dev/hidg1")),
        mouse_mode=str(hid.get("mouse_mode", "absolute_16")),
        screen_width=int(hid.get("screen_width", 1920)),
        screen_height=int(hid.get("screen_height", 1080)),
        action_delay_ms=int(hid.get("action_delay_ms", 150)),
        start_delay_ms=int(hid.get("start_delay_ms", 150)),
        non_ascii_mode=str(hid.get("non_ascii_mode", "powershell")),
        powershell_wait_ms=int(hid.get("powershell_wait_ms", 1800)),
        non_ascii_focus_clicks=int(hid.get("non_ascii_focus_clicks", 1)),
        non_ascii_focus_click_interval_ms=int(hid.get("non_ascii_focus_click_interval_ms", 100)),
        ensure_caps_lock=bool(hid.get("ensure_caps_lock", True)),
        caps_lock_wait_ms=int(hid.get("caps_lock_wait_ms", 900)),
        template_path=str(hid.get("template_path", "/userdata/rk_gateway/templates/MarkInfo_Config_100.json")),
    )
    device_type = str(device.get("type", ""))
    profiles_config = _load_profiles_config(profiles, device_type, hid_config.template_path)

    return AppConfig(
        device=DeviceConfig(
            id=str(device.get("id", "glkvm-gateway")),
            location=str(device.get("location", "")),
            type=str(device.get("type", "")),
        ),
        local_api=LocalApiConfig(
            enabled=bool(local_api.get("enabled", True)),
            host=str(local_api.get("host", "0.0.0.0")),
            port=int(local_api.get("port", 8080)),
        ),
        storage=StorageConfig(
            event_log_path=str(storage.get("event_log_path", "/userdata/rk_gateway/state/events.jsonl")),
        ),
        patient_api=PatientApiConfig(
            enabled=bool(patient_api.get("enabled", True)),
            endpoint=str(patient_api.get("endpoint", "")),
            timeout_seconds=int(patient_api.get("timeout_seconds", 10)),
            user_agent=str(patient_api.get("user_agent", "GLKVM-Gateway")),
            raw_dir=str(patient_api.get("raw_dir", "/userdata/rk_gateway/state/api_raw")),
        ),
        glkvm_api=GlkvmApiConfig(
            enabled=bool(glkvm_api.get("enabled", True)),
            base_url=str(glkvm_api.get("base_url", "https://127.0.0.1")).rstrip("/"),
            username=str(glkvm_api.get("username", "admin")),
            password=str(glkvm_api.get("password", "")),
            timeout_seconds=int(glkvm_api.get("timeout_seconds", 10)),
            verify_tls=bool(glkvm_api.get("verify_tls", False)),
            mouse_output=str(glkvm_api.get("mouse_output", "usb")),
        ),
        hid=hid_config,
        workflow=WorkflowConfig(
            patient_code_min_length=int(workflow.get("patient_code_min_length", 8)),
            selection_timeout_seconds=int(workflow.get("selection_timeout_seconds", 60)),
        ),
        profiles=profiles_config,
        screenshot=ScreenshotConfig(
            enabled=bool(screenshot.get("enabled", True)),
            endpoint=str(screenshot.get("endpoint", "https://127.0.0.1/api/streamer/snapshot")),
            timeout_seconds=int(screenshot.get("timeout_seconds", 5)),
            verify_tls=bool(screenshot.get("verify_tls", False)),
            output_dir=str(screenshot.get("output_dir", "/userdata/rk_gateway/state/screenshots")),
        ),
        display=DisplayConfig(
            enabled=bool(display.get("enabled", False)),
            framebuffer=str(display.get("framebuffer", "/dev/fb0")),
            width=int(display.get("width", 180)),
            height=int(display.get("height", 456)),
            rotation=int(display.get("rotation", 0)),
            ip_address=str(display.get("ip_address", "")),
            font_regular=str(
                display.get("font_regular", "/etc/rm10-gui/fonts/IBMPlexSansSC-Regular.ttf")
            ),
            font_medium=str(
                display.get("font_medium", "/etc/rm10-gui/fonts/IBMPlexSansSC-Medium.ttf")
            ),
            vendor_service=str(display.get("vendor_service", "/etc/init.d/S39gl-kvm-gui")),
            vendor_pidfile=str(display.get("vendor_pidfile", "/var/run/gl_kvm_gui.pid")),
            startup_seconds=float(display.get("startup_seconds", 1.8)),
            result_seconds=float(display.get("result_seconds", 3.0)),
            large_font=bool(display.get("large_font", True)),
            show_ip=bool(display.get("show_ip", True)),
            show_profile=bool(display.get("show_profile", True)),
        ),
        scanner=ScannerConfig(
            enabled=bool(scanner.get("enabled", False)),
            event_device=str(scanner.get("event_device", "")),
            min_length=int(scanner.get("min_length", 1)),
            terminator_keys=list(scanner.get("terminator_keys", ["KEY_ENTER", "KEY_KPENTER"])),
            name_contains=str(scanner.get("name_contains", "")),
            vendor_id=_optional_usb_id(scanner.get("vendor_id")),
            product_id=_optional_usb_id(scanner.get("product_id")),
            reconnect_seconds=float(scanner.get("reconnect_seconds", 2.0)),
            max_inter_key_ms=int(scanner.get("max_inter_key_ms", 300)),
            exclusive_grab=bool(scanner.get("exclusive_grab", False)),
        ),
        buttons=ButtonsConfig(
            enabled=bool(buttons.get("enabled", True)),
            event_device=str(buttons.get("event_device", "")),
            name_contains=str(buttons.get("name_contains", "")),
            vendor_id=_optional_usb_id(buttons.get("vendor_id")),
            product_id=_optional_usb_id(buttons.get("product_id")),
            next_key=str(buttons.get("next_key", "KEY_UP")).upper(),
            confirm_key=str(buttons.get("confirm_key", "KEY_DOWN")).upper(),
            reconnect_seconds=float(buttons.get("reconnect_seconds", 2.0)),
            debounce_ms=int(buttons.get("debounce_ms", 150)),
            exclusive_grab=bool(buttons.get("exclusive_grab", False)),
        ),
        msc=MscConfig(
            enabled=bool(msc.get("enabled", True)),
            gadget_dir=str(msc.get("gadget_dir", "/sys/kernel/config/usb_gadget/rockchip")),
            functions=list(msc.get("functions", ["mass_storage.0", "mass_storage.1"])),
            function=str(msc.get("function", "mass_storage.1")),
            image_path=str(msc.get("image_path", "/userdata/rk_gateway/msc/ums_shared.img")),
            image_size_mb=int(msc.get("image_size_mb", 128)),
            label=str(msc.get("label", "RKREPORT")),
            mount_dir=str(msc.get("mount_dir", "/tmp/rk_gateway_msc_mount")),
            output_dir=str(msc.get("output_dir", "/userdata/rk_gateway/reports_pdf")),
            state_dir=str(msc.get("state_dir", "/userdata/rk_gateway/state/msc")),
            poll_interval_seconds=int(msc.get("poll_interval_seconds", 2)),
            stable_seconds=int(msc.get("stable_seconds", 2)),
            quiet_seconds=int(msc.get("quiet_seconds", 2)),
            init_baseline=bool(msc.get("init_baseline", True)),
            copy_recursive=bool(msc.get("copy_recursive", True)),
            ignore_names=list(msc.get("ignore_names", ["System Volume Information", "$RECYCLE.BIN"])),
            detach_before_read=bool(msc.get("detach_before_read", False)),
            manage_backing_file=bool(msc.get("manage_backing_file", True)),
            read_method=str(msc.get("read_method", "fat_image")),
            upload_before_reattach=bool(msc.get("upload_before_reattach", False)),
        ),
        report_pdf=ReportPdfConfig(
            enabled=bool(report_pdf.get("enabled", True)),
            output_dir=str(report_pdf.get("output_dir", "/userdata/rk_gateway/reports_pdf")),
        ),
        report_upload=ReportUploadConfig(
            enabled=bool(report_upload.get("enabled", True)),
            endpoint=str(
                report_upload.get(
                    "endpoint",
                    "http://192.168.112.139:9061/api/client/uploadOriginalReport",
                )
            ),
            report_info_path=str(
                report_upload.get(
                    "report_info_path",
                    "/userdata/rk_gateway/device/ReportInfo.xml",
                )
            ),
            state_dir=str(report_upload.get("state_dir", "/userdata/rk_gateway/state/report_upload")),
            poll_interval_seconds=int(report_upload.get("poll_interval_seconds", 5)),
            timeout_seconds=int(report_upload.get("timeout_seconds", 30)),
            retry_interval_seconds=int(report_upload.get("retry_interval_seconds", 60)),
            max_attempts=int(report_upload.get("max_attempts", 3)),
            init_baseline=bool(report_upload.get("init_baseline", True)),
        ),
        logging=LoggingConfig(level=str(logging.get("level", "INFO")).upper()),
    )


def _optional_usb_id(value: Any) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, str):
        return int(value, 0)
    return int(value)


def _load_profiles_config(raw: dict[str, Any], device_type: str, template_path: str) -> ProfilesConfig:
    enabled = bool(raw.get("enabled", True))
    active = str(raw.get("active", "bodypass"))
    raw_items = raw.get("items", [])
    items: list[ProfileConfig] = []
    if isinstance(raw_items, list):
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                raise ValueError("profiles.items entries must be mappings")
            profile_id = str(raw_item.get("id", "")).strip()
            if not profile_id:
                raise ValueError("profiles.items[].id is required")
            display_name = str(raw_item.get("display_name", profile_id)).strip() or profile_id
            aliases = raw_item.get("device_type_aliases", [])
            if isinstance(aliases, str):
                aliases = [aliases]
            if not isinstance(aliases, list):
                raise ValueError(f"profiles.items[{profile_id}].device_type_aliases must be a list")
            normalized_aliases = [str(alias).strip() for alias in aliases if str(alias).strip()]
            if not normalized_aliases:
                normalized_aliases = [display_name]
            items.append(
                ProfileConfig(
                    id=profile_id,
                    display_name=display_name,
                    device_type_aliases=normalized_aliases,
                    template_path=str(raw_item.get("template_path", template_path)),
                    enabled=bool(raw_item.get("enabled", True)),
                    post_save_confirm=_load_post_save_confirm(raw_item.get("post_save_confirm", {})),
                )
            )
    if not items:
        items.append(
            ProfileConfig(
                id=active or "bodypass",
                display_name=device_type or active or "BodyPass",
                device_type_aliases=[value for value in (device_type, active, "BodyPass") if value],
                template_path=template_path,
                enabled=True,
                post_save_confirm=_load_post_save_confirm({}),
            )
        )
    return ProfilesConfig(enabled=enabled, active=active, items=items)


def _load_post_save_confirm(raw: Any) -> ProfilePostSaveConfirmConfig:
    if not isinstance(raw, dict):
        raw = {}
    return ProfilePostSaveConfirmConfig(
        enabled=bool(raw.get("enabled", False)),
        after_event_index=int(raw.get("after_event_index", 6)),
        after_event_text=str(raw.get("after_event_text", "save")),
        click_x=int(raw.get("click_x", 1300)),
        click_y=int(raw.get("click_y", 263)),
        click_wait_ms=int(raw.get("click_wait_ms", 700)),
        wait_key=str(raw.get("wait_key", "KEY_DOWN")),
        display_state=str(raw.get("display_state", "profile_wait")),
        display_title=str(raw.get("display_title", "等待数据传输")),
        display_detail=str(raw.get("display_detail", "数据传输完成后请按下右键")),
    )
