param([string]$Python = "python")

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --clean --windowed --onedir --name NooBlox `
        --collect-all rapidocr --collect-binaries onnxruntime --hidden-import onnxruntime `
        --copy-metadata rapidocr --copy-metadata Pillow --copy-metadata onnxruntime `
        --copy-metadata numpy --copy-metadata opencv-python-headless `
        NooBlox.pyw
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller exited with code $LASTEXITCODE" }
    Copy-Item -LiteralPath 'README.md', 'LICENSE' -Destination 'dist/NooBlox'
} finally {
    Pop-Location
}
