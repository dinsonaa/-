# OpenUltron 繁體中文版：安裝 / 更新（裝在 D 槽）
# 第一次: 雙擊「安裝.cmd」。之後更新: 雙擊桌面「更新 Ultron」。
$ErrorActionPreference = 'Stop'
$Dir   = 'D:\OpenUltron'
$Tools = 'D:\OpenUltron-zh'
$Here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Keys  = Join-Path $env:USERPROFILE '.openjarvis\cloud-keys.env'
$Raw   = 'https://raw.githubusercontent.com/dinsonaa/-/refs/heads/claude/fervent-mccarthy-1clskj/openultron-zh'

function Need($exe, $id, $name) {
  if (Get-Command $exe -ErrorAction SilentlyContinue) { Write-Host "$name 已安裝"; return }
  Write-Host "安裝 $name ..."
  winget install --id $id -e --location "D:\Tools\$exe" --accept-source-agreements --accept-package-agreements
  $env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
  if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) {
    throw "$name 裝好了但還找不到，請關掉視窗再執行一次。"
  }
}

Write-Host '== 1/7 關閉執行中的 Ultron =='
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -like "*$Dir\*" -and $_.ProcessId -ne $PID } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Host '== 2/7 檢查工具 =='
Need git    'Git.Git'           'Git'
Need uv     'astral-sh.uv'      'uv'
Need node   'OpenJS.NodeJS.LTS' 'Node.js'
Need ollama 'Ollama.Ollama'     'Ollama（Gemini 忙線時的備用大腦）'

Write-Host '== 把資料搬到 D 槽 =='
# 資料夾搬到 D:\OpenUltron-data，原位置留 junction（程式照舊路徑讀，實際在 D 槽）
$Data = 'D:\OpenUltron-data'
function MoveToD($src, $name) {
  $dst = Join-Path $Data $name
  $item = Get-Item $src -Force -ErrorAction SilentlyContinue
  if ($item -and $item.LinkType -eq 'Junction') { return }
  New-Item -ItemType Directory -Force $dst | Out-Null
  if ($item) {
    Write-Host "  搬移 $src -> $dst"
    robocopy $src $dst /E /MOVE /R:1 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "搬移失敗: $src" }
    if (Test-Path $src) { Remove-Item $src -Recurse -Force }
  }
  New-Item -ItemType Directory -Force (Split-Path $src) | Out-Null
  New-Item -ItemType Junction -Path $src -Target $dst | Out-Null
}
Get-Process 'ollama*' -ErrorAction SilentlyContinue | ForEach-Object {
  try { $_ | Stop-Process -Force -ErrorAction Stop } catch { }
}
Start-Sleep 2
if (Get-Process 'ollama*' -ErrorAction SilentlyContinue) {
  Write-Host '  Ollama 正以系統管理員身分執行、關不掉，這次先不搬 Ollama。' -ForegroundColor Yellow
  Write-Host '  請重新開機後再按一次「更新 Ultron」。' -ForegroundColor Yellow
} else {
  MoveToD "$env:LOCALAPPDATA\Programs\Ollama"    'ollama-program'
  # 模型用 Ollama 官方的 OLLAMA_MODELS 指到 D 槽（junction 會讓 Ollama 讀不到模型清單）
  $oh = "$env:USERPROFILE\.ollama"; $om = "$Data\ollama-models\models"
  $oi = Get-Item $oh -Force -ErrorAction SilentlyContinue
  if ($oi -and $oi.LinkType -eq 'Junction') {
    cmd /c rmdir "$oh"
    New-Item -ItemType Directory -Force $oh | Out-Null
    Get-ChildItem "$Data\ollama-models" -Force | Where-Object Name -ne 'models' |
      Copy-Item -Destination $oh -Recurse -Force
  } elseif (Test-Path "$oh\models") {
    New-Item -ItemType Directory -Force $om | Out-Null
    robocopy "$oh\models" $om /E /MOVE /R:1 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if (Test-Path "$oh\models") { Remove-Item "$oh\models" -Recurse -Force }
  }
  New-Item -ItemType Directory -Force $om | Out-Null
  [Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $om, 'User')
  $env:OLLAMA_MODELS = $om
}
MoveToD "$env:USERPROFILE\.cache\huggingface"    'huggingface'
MoveToD "$env:LOCALAPPDATA\uv"                   'uv-cache'
MoveToD "$env:APPDATA\uv"                        'uv-python'
MoveToD "$env:LOCALAPPDATA\npm-cache"            'npm-cache'
MoveToD "$env:LOCALAPPDATA\ms-playwright"        'ms-playwright'
MoveToD "$env:USERPROFILE\.openjarvis"           'openjarvis'
$ollamaApp = "$env:LOCALAPPDATA\Programs\Ollama\ollama app.exe"
if (Test-Path $ollamaApp) { Start-Process $ollamaApp; Start-Sleep 3 }

Write-Host '== 3/7 下載 / 更新 OpenUltron =='
if (Test-Path "$Dir\.git") {
  git -C $Dir checkout -- .
  git -C $Dir pull --ff-only
} else {
  git clone --depth 1 https://github.com/codeWithNitish01/OpenUltron.git $Dir
}
if ($LASTEXITCODE) { throw 'git 失敗' }

Write-Host '== 4/7 Python 套件 =='
Push-Location $Dir
uv sync --extra desktop --extra voice --extra ultron-desktop --extra browser
if ($LASTEXITCODE) { throw 'uv sync 失敗' }

Write-Host '== 5/7 套用中文化 =='
& "$Dir\.venv\Scripts\python.exe" "$Here\zh_patch.py" $Dir
if ($LASTEXITCODE) { throw '中文化失敗' }

Write-Host '== 6/7 前端套件 =='
Push-Location "$Dir\frontend"
npm install
if ($LASTEXITCODE) { throw 'npm install 失敗' }
Pop-Location; Pop-Location

Write-Host '== 7/7 設定 =='
New-Item -ItemType Directory -Force (Split-Path $Keys) | Out-Null
$lines = @(); if (Test-Path $Keys) { $lines = @(Get-Content $Keys -Encoding UTF8) }
function SetKey($k, $v) {
  $script:lines = @($script:lines | Where-Object { $_ -notmatch "^\s*$k=" }) + "$k=$v"
}
$hasProvider = $lines -match '^\s*ULTRON_PROVIDER=.+'
if (-not $hasProvider -and -not ($lines -match '^\s*GEMINI_API_KEY=.+')) {
  $sec = Read-Host '請貼上 Gemini API key（Google AI Studio 申請，輸入時不顯示）' -AsSecureString
  $key = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
  $key = $key -replace '[\x00-\x20]', ''  # Ctrl+V 在這裡不會貼上，只會變成控制字元
  if ($key.Length -lt 20) {
    Write-Host '  key 沒貼進去（這裡要用滑鼠右鍵貼上，不能用 Ctrl+V）。先略過，之後可再設定。' -ForegroundColor Yellow
    $key = ''
  }
  if ($key.Trim()) { SetKey 'GEMINI_API_KEY' $key.Trim() }
}
if (-not $hasProvider) {  # 已選過大腦（例如 NVIDIA）就不覆蓋
  SetKey 'ULTRON_PROVIDER'    'gemini'
  SetKey 'ULTRON_BRAIN_MODEL' 'gemini-flash-latest'
}
SetKey 'ULTRON_STT_LANGUAGE'  'zh'
SetKey 'ULTRON_DESKTOP_STT'   'small'
SetKey 'ULTRON_VOICE'         'zh-TW-YunJheNeural'
[IO.File]::WriteAllLines($Keys, [string[]]$lines, (New-Object Text.UTF8Encoding $false))

if (-not ((ollama list) -match 'qwen3.5:2b')) {
  Write-Host '下載備用本機模型 qwen3.5:2b（約 2 GB，只有第一次）...'
  ollama pull qwen3.5:2b
}

# 更新工具放到 D:\OpenUltron-zh
New-Item -ItemType Directory -Force $Tools | Out-Null
if ((Resolve-Path $Here).Path -ne (Resolve-Path $Tools).Path) {
  Copy-Item "$Here\install.ps1", "$Here\zh_patch.py", "$Here\zh_ui.py" $Tools -Force
}
$upd = @"
@echo off
chcp 65001 >nul
echo 下載最新中文化檔案...
powershell -NoProfile -ExecutionPolicy Bypass -Command "foreach (`$f in 'install.ps1','zh_patch.py','zh_ui.py') { Invoke-WebRequest ('$Raw/' + `$f) -OutFile ('%~dp0' + `$f) -UseBasicParsing }"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
pause
"@
[IO.File]::WriteAllText("$Tools\update.cmd", $upd.Replace("`n", "`r`n"), (New-Object Text.UTF8Encoding $false))

$sh = New-Object -ComObject WScript.Shell
$desk = [Environment]::GetFolderPath('Desktop')
$s = $sh.CreateShortcut("$desk\Ultron 中文.lnk")
$s.TargetPath = "$Dir\Start Ultron.cmd"; $s.WorkingDirectory = $Dir; $s.Save()
$s = $sh.CreateShortcut("$desk\更新 Ultron.lnk")
$s.TargetPath = "$Tools\update.cmd"; $s.WorkingDirectory = $Tools; $s.Save()

Write-Host ''
Write-Host '完成！正在啟動 Ultron...'
Write-Host '以後要更新：雙擊桌面「更新 Ultron」。'
Start-Process "$Dir\Start Ultron.cmd" -WorkingDirectory $Dir
