# GLKVM Gateway

Lightweight gateway service for GLKVM / RM10 / Buildroot devices.

This is not a full RK3568/RK3588 Debian gateway copy. It is the minimum GLKVM
port for patient lookup and HID form input:

1. Receive a barcode from a USB keyboard-style scanner or HTTP `/scan`.
2. Query the patient API.
3. Build HID actions from `templates/MarkInfo_Config_100.json`.
4. Use `/dev/hidg0` for keyboard output.
5. Use the official GLKVM `/api/ws` channel for absolute mouse clicks.

No vision recognition is used. The service does not open Windows software by
itself and does not rebuild the vendor USB gadget.

## Verified Target

- OS: Buildroot 2024.02
- Python: 3.12
- Writable data: `/userdata`
- Runtime path: `/userdata/rk_gateway`
- Keyboard HID: `/dev/hidg0`
- GLKVM mouse: official `/api/ws`
- Scanner: `/dev/input/event*`
- Startup hook: `/etc/kvmd/user/scripts/S??*`

## Manual Run

```sh
sh /userdata/rk_gateway/scripts/run.sh
sh /userdata/rk_gateway/scripts/stop.sh
```

## Autostart

Install the startup hook:

```sh
sh /userdata/rk_gateway/scripts/install_autostart.sh
```

Manual hook control:

```sh
/etc/kvmd/user/scripts/S90rk-gateway status
/etc/kvmd/user/scripts/S90rk-gateway restart
/etc/kvmd/user/scripts/S90rk-gateway stop
```

## Mouse Backend

Do not write directly to GLKVM's `/dev/hidg1` for absolute mouse control. The
vendor KVM process owns that endpoint. Use the official websocket backend:

```yaml
glkvm_api:
  enabled: true
  base_url: "https://127.0.0.1"
  username: "admin"
  password: "<device-local password only>"
  verify_tls: false
  mouse_output: "usb"

hid:
  mouse_mode: "glkvm_ws"
```

## JSON Template

Default path:

```yaml
hid:
  template_path: "/userdata/rk_gateway/templates/MarkInfo_Config_100.json"
```

Supported actions:

- `clickType: 0`: click only.
- `clickType: 1`: click and type the patient field named by `text`.
- `clickType: 7`: conditional click, usually sex selection such as `sex:男`.

Example:

```json
{
  "eventClassList": [
    {"index": 0, "clickType": 1, "x": 500, "y": 300, "text": "patient_id"},
    {"index": 1, "clickType": 1, "x": 500, "y": 360, "text": "patient_name"},
    {"index": 2, "clickType": 7, "x": 650, "y": 420, "text": "sex:男"}
  ]
}
```

## Local API

Health:

```sh
curl -sS http://127.0.0.1:8080/health
```

Manual HID tests:

```sh
curl -sS -X POST http://127.0.0.1:8080/hid/type \
  -H "Content-Type: application/json" \
  -d '{"text":"test123"}'

curl -sS -X POST http://127.0.0.1:8080/hid/click \
  -H "Content-Type: application/json" \
  -d '{"x":960,"y":540}'
```

Template inspect, validate, upload:

```sh
curl -sS http://127.0.0.1:8080/template

curl -sS -X POST http://127.0.0.1:8080/template/validate \
  -H "Content-Type: application/json" \
  -d @MarkInfo_Config_100.json

curl -sS -X POST http://127.0.0.1:8080/template \
  -H "Content-Type: application/json" \
  -d @MarkInfo_Config_100.json
```

Safe preview. This queries the patient API and builds the HID task without
executing mouse or keyboard output:

```sh
curl -sS -X POST http://127.0.0.1:8080/scan/preview \
  -H "Content-Type: application/json" \
  -d '{"code":"P2605260007"}'

curl -sS -X POST http://127.0.0.1:8080/scan \
  -H "Content-Type: application/json" \
  -d '{"code":"P2605260007","dry_run":true}'
```

Real scan. This executes HID actions:

```sh
curl -sS -X POST http://127.0.0.1:8080/scan \
  -H "Content-Type: application/json" \
  -d '{"code":"P2605260007"}'
```

## Scanner

The service discovers USB keyboard-style barcode scanners from
`/dev/input/event*`. It does not require `/dev/input/by-id`.

```yaml
scanner:
  enabled: true
  event_device: ""
  name_contains: ""
  vendor_id: ""
  product_id: ""
  min_length: 8
  terminator_keys: ["KEY_ENTER", "KEY_KPENTER"]
  reconnect_seconds: 2.0
  max_inter_key_ms: 300
  exclusive_grab: false
```

Inspect scanner discovery:

```sh
curl -sS http://127.0.0.1:8080/scanner/devices
```

## Local Panel

The RM10 panel is `/dev/fb0`. The service pauses the vendor GUI while rendering
its own status page. Stopping the gateway restores the vendor GUI.

States:

- `connected`
- `waiting`
- `querying`
- `processing`
- `complete`
- `error`
