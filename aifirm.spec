# aifirm.spec — PyInstaller build spec for AI Firm.app
#
# Build:
#   pip install pyinstaller PySide6 qasync
#   pyinstaller aifirm.spec
#
# Output: dist/AI Firm.app  (double-click to launch, no terminal needed)
#
# Icon: place a 1024×1024 PNG at assets/icon.png then run:
#   mkdir assets/icon.iconset
#   sips -z 16 16     assets/icon.png --out assets/icon.iconset/icon_16x16.png
#   sips -z 32 32     assets/icon.png --out assets/icon.iconset/icon_16x16@2x.png
#   sips -z 32 32     assets/icon.png --out assets/icon.iconset/icon_32x32.png
#   sips -z 64 64     assets/icon.png --out assets/icon.iconset/icon_32x32@2x.png
#   sips -z 128 128   assets/icon.png --out assets/icon.iconset/icon_128x128.png
#   sips -z 256 256   assets/icon.png --out assets/icon.iconset/icon_128x128@2x.png
#   sips -z 256 256   assets/icon.png --out assets/icon.iconset/icon_256x256.png
#   sips -z 512 512   assets/icon.png --out assets/icon.iconset/icon_256x256@2x.png
#   sips -z 512 512   assets/icon.png --out assets/icon.iconset/icon_512x512.png
#   sips -z 1024 1024 assets/icon.png --out assets/icon.iconset/icon_512x512@2x.png
#   iconutil -c icns assets/icon.iconset -o assets/icon.icns
#
# Until the icon is ready, remove the `icon=` lines below and a default
# Python icon will be used.

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Collect LangGraph and related package data
extra_datas = []
extra_datas += collect_data_files("langgraph")
extra_datas += collect_data_files("langchain_core")

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    datas=[
        ("prompts",  "prompts"),   # agent system-prompt .md files
        *extra_datas,
    ],
    hiddenimports=[
        "qasync",
        "ollama",
        "httpx",
        "langgraph",
        "langgraph.graph",
        "langchain_core",
        *collect_submodules("langgraph"),
        *collect_submodules("langchain_core"),
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["rich", "PyQt5", "PyQt6"],   # exclude competing Qt bindings
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AI Firm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,          # no terminal window attached
    disable_windowed_traceback=False,
    icon="assets/icon.icns",   # remove this line if icon not yet created
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AI Firm",
)

app = BUNDLE(
    coll,
    name="AI Firm.app",
    icon="assets/icon.icns",   # remove this line if icon not yet created
    bundle_identifier="com.jianyulong.aifirm",
    version="1.0.0",
    info_plist={
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,   # honours macOS dark/light mode
        "CFBundleShortVersionString": "1.0.0",
    },
)
