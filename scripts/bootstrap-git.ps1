# ============================================================
# ICM Marcus — One-time GitHub Bootstrap Script
# ------------------------------------------------------------
# Initializes git, creates the first commit, and pushes to the
# remote repo: https://github.com/starright00631-dev/llm-wiki-finance
#
# Usage (run from project root):
#   powershell -ExecutionPolicy Bypass -File scripts\bootstrap-git.ps1
#
# Prerequisites:
#   - git installed and on PATH
#   - gh CLI installed OR a git credential helper configured
#   - Run from the project root (where .gitignore lives)
# ============================================================

param(
    [string]$RemoteUrl = "https://github.com/starright00631-dev/llm-wiki-finance.git",
    [string]$Branch = "main",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectRoot

Write-Host "================================================" -ForegroundColor Cyan
Write-Host "  ICM Marcus — GitHub Bootstrap" -ForegroundColor Cyan
Write-Host "================================================" -ForegroundColor Cyan
Write-Host "Project root: $ProjectRoot"
Write-Host "Remote:       $RemoteUrl"
Write-Host "Branch:       $Branch"
if ($DryRun) { Write-Host "MODE: DRY-RUN (no writes)" -ForegroundColor Yellow }
Write-Host ""

# ---- 1. Verify .gitignore exists ----
if (-not (Test-Path ".gitignore")) {
    Write-Error "FATAL: .gitignore not found at project root. Aborting."
    exit 1
}

# ---- 2. Check for accidental secret files ----
$secretFiles = @("web/.env", ".env")
foreach ($f in $secretFiles) {
    if (Test-Path $f) {
        Write-Host "[OK] Secret file exists (will be gitignored): $f" -ForegroundColor Green
    }
}

# ---- 3. Initialize git repo if needed ----
if (-not (Test-Path ".git")) {
    Write-Host "[STEP 1] Initializing git repository..." -ForegroundColor Yellow
    if (-not $DryRun) { git init }
    Write-Host "[DONE] git init" -ForegroundColor Green
} else {
    Write-Host "[SKIP] .git/ already exists" -ForegroundColor DarkGray
}

# ---- 4. Configure local repo (safe defaults, do NOT touch global config) ----
Write-Host "[STEP 2] Setting local git config..." -ForegroundColor Yellow
if (-not $DryRun) {
    # Only set if not already set
    $currentBranch = git config --get init.defaultBranch 2>$null
    if (-not $currentBranch) {
        git config init.defaultBranch $Branch
    }
    # Ensure line endings are handled correctly on Windows
    git config core.autocrlf true
    git config core.safecrlf warn
}
Write-Host "[DONE] Local config set" -ForegroundColor Green

# ---- 5. Add remote if not present ----
Write-Host "[STEP 3] Configuring remote 'origin'..." -ForegroundColor Yellow
if (-not $DryRun) {
    $existingRemote = git remote get-url origin 2>$null
    if ($existingRemote -and $existingRemote -ne $RemoteUrl) {
        Write-Host "  Existing remote URL differs. Updating..." -ForegroundColor Yellow
        git remote set-url origin $RemoteUrl
    } elseif (-not $existingRemote) {
        git remote add origin $RemoteUrl
    }
    Write-Host "  origin -> $RemoteUrl" -ForegroundColor Green
}

# ---- 6. Stage files (respect .gitignore) ----
Write-Host "[STEP 4] Staging files..." -ForegroundColor Yellow
if (-not $DryRun) {
    # Stage everything except gitignored files
    git add -A
}
# Show what would be committed
$stagedCount = (git diff --cached --name-only 2>$null | Measure-Object -Line).Lines
Write-Host "  Files staged: $stagedCount" -ForegroundColor Green

# ---- 7. Verify no secrets are staged ----
Write-Host "[STEP 5] Security check — verifying no .env files are staged..." -ForegroundColor Yellow
$stagedSecrets = git diff --cached --name-only 2>$null | Where-Object { $_ -match '\.env$' -or $_ -match 'secret' -or $_ -match 'credential' }
if ($stagedSecrets) {
    Write-Error "FATAL: Secret files detected in staging area! Aborting.`n  Files: $stagedSecrets"
    exit 1
}
Write-Host "  [OK] No secrets staged" -ForegroundColor Green

# ---- 8. Create first commit ----
Write-Host "[STEP 6] Creating first commit..." -ForegroundColor Yellow
$commitMsg = @"
Initial commit: ICM Marcus — Morning Brief & Research Audit System

- Node.js (Koa) backend + Python pipeline + GLM-4-Flash LLM
- 9-page editorial UI (landing, query, upload, wiki, compare, ticker, viewer, demo)
- 12-gate mechanical audit + 4-pass deep audit + ComplianceGate
- Anti-faking guardrails: source_url required, verbatim_quotes, falsification criteria
- SSE streaming for real-time pipeline progress

Tech stack: Koa 2.15, koa-static, koa-bodyparser, Python stdlib + local src/, GLM-4-Flash
"@
if (-not $DryRun) {
    git commit -m $commitMsg
}
Write-Host "  [DONE] First commit created" -ForegroundColor Green

# ---- 9. Push to GitHub ----
if (-not $DryRun) {
    Write-Host "[STEP 7] Pushing to GitHub..." -ForegroundColor Yellow
    # Use gh credential helper if available
    $ghAvailable = $null
    try { $ghAvailable = Get-Command gh -ErrorAction Stop } catch {}
    if ($ghAvailable) {
        Write-Host "  Using gh CLI credential helper..." -ForegroundColor DarkGray
        git -c credential.helper='!gh auth git-credential' push -u origin $Branch
    } else {
        Write-Host "  gh CLI not found — using default credential helper..." -ForegroundColor DarkGray
        git push -u origin $Branch
    }
    Write-Host "  [DONE] Pushed to $RemoteUrl" -ForegroundColor Green
} else {
    Write-Host "[STEP 7] DRY-RUN: skipping push" -ForegroundColor Yellow
}

# ---- 10. Summary ----
Write-Host ""
Write-Host "================================================" -ForegroundColor Cyan
Write-Host "  Bootstrap Complete" -ForegroundColor Cyan
Write-Host "================================================" -ForegroundColor Cyan
Write-Host "Repo:    https://github.com/starright00631-dev/llm-wiki-finance"
Write-Host "Branch:  $Branch"
Write-Host ""
Write-Host "Next steps:" -ForegroundColor Yellow
Write-Host "  1. Verify on GitHub: https://github.com/starright00631-dev/llm-wiki-finance"
Write-Host "  2. For PaaS deploy, see render.yaml (one-click Render deployment)"
Write-Host "  3. For local dev: cd web && npm install && npm start"
Write-Host "  4. Configure web/.env from web/.env.example (LLM_API_KEY etc.)"
Write-Host ""
