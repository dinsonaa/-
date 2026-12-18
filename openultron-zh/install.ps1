# OpenUltron 繁體中文版安裝到 D 槽
# 用法: 雙擊「安裝.cmd」（同資料夾）
$ErrorActionPreference = 'Stop'
$Dir   = 'D:\OpenUltron'
$Here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Keys  = Join-Path $env:USERPROFILE '.openjarvis\cloud-keys.env'

function Need($exe, $id, $name) {
  if (Get-Command $exe -ErrorAction SilentlyContinue) { Write-Host "$name 已安裝"; return }
  Write-Host "安裝 $name ..."
  winget install --id $id -e --accept-source-agreements --accept-package-agreements
  $env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
  if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) {
    throw "$name 裝好了但還找不到，請關掉視窗再執行一次「安裝.cmd」。"
  }
}

Write-Host '== 1/6 檢查工具 =='
Need git  'Git.Git'           'Git'
Need uv   'astral-sh.uv'      'uv'
Need node 'OpenJS.NodeJS.LTS' 'Node.js'
Need ollama 'Ollama.Ollama'   'Ollama（Gemini 忙線時的備用大腦）'

Write-Host '== 2/6 下載 OpenUltron 到 D 槽 =='
if (Test-Path "$Dir\.git") {
  git -C $Dir checkout -- src/ultron/ultron_desktop.py src/ultron/server/ultron_brain.py frontend/src/pages/UltronPage.tsx src/ultron/server/browser_control.py frontend/index.html
  git -C $Dir pull --ff-only
} else {
  git clone --depth 1 https://github.com/codeWithNitish01/OpenUltron.git $Dir
}
if ($LASTEXITCODE) { throw 'git 失敗' }

Write-Host '== 3/6 Python 套件（較久） =='
Push-Location $Dir
uv sync --extra desktop --extra voice --extra ultron-desktop --extra browser
if ($LASTEXITCODE) { throw 'uv sync 失敗' }

Write-Host '== 4/6 套用中文化 =='
& "$Dir\.venv\Scripts\python.exe" "$Here\zh_patch.py" $Dir
if ($LASTEXITCODE) { throw '中文化失敗' }

Write-Host '== 5/6 前端套件 =='
Push-Location "$Dir\frontend"
npm install
if ($LASTEXITCODE) { throw 'npm install 失敗' }
Pop-Location; Pop-Location

Write-Host '== 6/6 設定 Gemini 與中文語音 =='
New-Item -ItemType Directory -Force (Split-Path $Keys) | Out-Null
$lines = @(); if (Test-Path $Keys) { $lines = @(Get-Content $Keys -Encoding UTF8) }
function SetKey($k, $v) {
  $script:lines = @($script:lines | Where-Object { $_ -notmatch "^\s*$k=" }) + "$k=$v"
}
if (-not ($lines -match '^\s*GEMINI_API_KEY=.+')) {
  $sec = Read-Host '請貼上 Gemini API key（Google AI Studio 申請，輸入時不顯示）' -AsSecureString
  $key = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
  if ($key.Trim()) { SetKey 'GEMINI_API_KEY' $key.Trim() }
}
SetKey 'ULTRON_PROVIDER'      'gemini'
SetKey 'ULTRON_BRAIN_MODEL'   'gemini-flash-latest'
SetKey 'ULTRON_STT_LANGUAGE'  'zh'
SetKey 'ULTRON_DESKTOP_STT'   'small'
SetKey 'ULTRON_VOICE'         'zh-TW-YunJheNeural'
[IO.File]::WriteAllLines($Keys, [string[]]$lines, (New-Object Text.UTF8Encoding $false))

Write-Host '下載備用本機模型 qwen3.5:2b（約 2 GB）...'
ollama pull qwen3.5:2b

$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Ultron 中文.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = "$Dir\Start Ultron.cmd"; $s.WorkingDirectory = $Dir; $s.Save()

Write-Host ''
Write-Host '完成！桌面捷徑「Ultron 中文」或 D:\OpenUltron\Start Ultron.cmd 啟動。'
Write-Host '先說英文 "Ultron"，再說中文指令，例如：Ultron，現在幾點？'
