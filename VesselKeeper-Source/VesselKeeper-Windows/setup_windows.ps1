$ErrorActionPreference = 'Stop'

$msys = 'C:\msys64'
$bash = Join-Path $msys 'usr\bin\bash.exe'
$python = Join-Path $msys 'ucrt64\python.exe'

if (-not (Test-Path $bash)) {
    Write-Host 'MSYS2 not found. Installing via winget...'
    winget install --id MSYS2.MSYS2 --exact --accept-source-agreements --accept-package-agreements
}

if (-not (Test-Path $bash)) {
    throw 'MSYS2 was not installed at C:\msys64. Install it manually from https://www.msys2.org/ and rerun this script.'
}

Write-Host 'Updating MSYS2 package database...'
& $bash -lc 'pacman -Syu --noconfirm'

Write-Host 'Installing GTK4, libadwaita, PyGObject and cryptography...'
& $bash -lc 'pacman -S --noconfirm mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-python-cryptography'

if (Test-Path $python) {
    & $python -c "import gi, cryptography; print('VesselKeeper Windows prerequisites OK')"
} else {
    Write-Warning 'Python was installed, but C:\msys64\ucrt64\python.exe was not found. Add C:\msys64\ucrt64 to PATH if needed.'
}

Write-Host ''
Write-Host 'Setup complete. Run build_exe_windows.bat to create the exe.'
