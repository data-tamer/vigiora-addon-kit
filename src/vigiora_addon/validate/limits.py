"""Limits and allowed sets of add-on manifest v1. Mirrors packages/addon-manifest/src/limits.ts."""

MANIFEST_MAX_BYTES = 64 * 1024
MARKDOWN_MAX_BYTES = 200 * 1024
COMPOSE_MAX_BYTES = 200 * 1024
LICENSE_MAX_BYTES = 200 * 1024
DOCKERFILE_MAX_BYTES = 256 * 1024
DOCKERFILE_MAX_COUNT = 8
ICON_MAX_BYTES = 200 * 1024
ICON_MIN_PX = 128
ICON_MAX_PX = 512
SCREENSHOT_MAX_COUNT = 6
SCREENSHOT_MAX_BYTES = 500 * 1024
SCREENSHOT_MAX_SIDE_PX = 2000

MANIFEST_PATH = "vigiora-addon.yaml"
README_PATH = "README.md"
HOWTO_PATH = "docs/how-to.md"
ICON_PATH = "images/icon.png"
LICENSE_PATH = "LICENSE"
DEFAULT_COMPOSE_PATH = "compose.yaml"
SCREENSHOT_EXTENSIONS = ("png", "jpg", "jpeg", "webp")

CATEGORIES = ("vision", "audio", "sensors", "automation", "analytics", "integration", "other")
ARCHES = ("amd64", "arm64")
OSES = ("linux", "macos", "windows")
GPU_VENDORS = ("nvidia", "amd", "intel", "apple")
DEVICES = ("usb", "zigbee", "bluetooth", "serial", "microphone", "speaker")
NETWORKS = ("none", "outbound", "host")
SCOPES = (
    "cameras:read", "streams:read", "events:write", "alerts:write",
    "recordings:read", "faces:read", "iot:read", "iot:write", "robot:control",
)
PRICE_MODELS = ("free", "per_camera_month", "per_server_month", "one_off")
SETTING_TYPES = ("text", "number", "switch", "choice", "list", "secret")
VIEW_KINDS = ("declared", "custom")
RUN_SOURCES = ("image", "build")
SUPPORTED_ADDON_API = 1
PRICE_MIN_USD = 0.5
PRICE_MAX_USD = 500

# Ids only Vigiora staff can register (the cloud checks this at submission; see add-on-manifest-v1.md).
RESERVED_IDS = (
    "objects", "plates", "faces", "vision", "core-ai", "guardian", "vigiora",
)
RESERVED_PREFIXES = ("vigiora-", "hal-", "official-")
