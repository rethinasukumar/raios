$ErrorActionPreference = "Stop"
$RepoUrl = "git+https://github.com/rethinasukumar/raios.git"

Write-Host "[RAIOS] Installing RAIOS (Your Personal Distributed Cloud)..." -ForegroundColor Cyan

if (Get-Command pipx -ErrorAction SilentlyContinue) {
    pipx install --force $RepoUrl
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    python -m pip install --user --upgrade $RepoUrl
} else {
    Write-Error "[RAIOS] Python 3.10+ (or pipx) is required. Install Python and retry."
    exit 1
}

Write-Host ""
Write-Host "[RAIOS] Installed successfully!" -ForegroundColor Green
Write-Host "Next steps:"
Write-Host "  raios doctor"
Write-Host "  raios region init"
Write-Host "  raios region deploy"
Write-Host "  raios app deploy synthetic-bank"
