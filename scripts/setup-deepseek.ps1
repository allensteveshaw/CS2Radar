$ErrorActionPreference='Stop'
$root=Join-Path $env:LOCALAPPDATA 'CS2Radar'
$file=Join-Path $root 'ai-user.xml'
Write-Host 'CS2Radar | 本机配置按量 API（仅当前 Windows 用户）'
Write-Host '1. DeepSeek 官方按量 API（deepseek-flash，版本随官方更新）'
Write-Host '2. 阿里云百炼北京通用 API Key（DeepSeek V4.1 Flash 1214）'
Write-Host '3. 删除已保存的 CS2Radar 密钥'
Write-Host '不支持 Token Plan / Coding Plan 专属密钥。请勿粘贴网站地址、账号密码或 AccessKey。'
$choice=Read-Host '输入 1、2 或 3，然后回车'
if ($choice -eq '3') {
  if ((Read-Host '仅删除本站保存的密钥，确认请输入 YES') -ceq 'YES') {
    if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
    Write-Host '本站本地密钥已删除。'
  }
  exit
}
if ($choice -notin '1','2') { exit }
$provider=if($choice -eq '1'){'deepseek'}else{'dashscope'}
function Get-KeyProblem([string]$text) {
    if ($text -match '^sk-(sp|cp)-') {return '识别到套餐专用密钥。请到百炼北京控制台的「API Key」页面创建通用按量密钥，或用 OpenCode 手动复核。'}
    if ($text -match '[*…]') {return '复制了遮挡后的密钥。请在控制台复制完整原文。'}
    if ($text -cnotmatch '^sk-') {return '未识别到 sk- 开头的 API Key。请只粘贴密钥，检查供应商与复制内容。'}
    if ($text -match '.+sk-') {return '发现多段密钥，请只粘贴一次。'}
    if ($text.Length -lt 12 -or $text.Length -gt 1024 -or $text -match '[^\x21-\x7e]') {return '长度异常或含空白、非英文符号。请重新复制一次完整的密钥。'}
}
try {
    $secret=Read-Host '请只粘贴一次按量 API Key，输入会隐藏' -AsSecureString
    $raw=[PSCredential]::new($provider,$secret).GetNetworkCredential().Password
    $trimChars=[char[]]@(32,9,10,13,34,39,0x200b,0xfeff,0x201c,0x201d)
    $raw=($raw.Trim($trimChars) -replace '^(Authorization:\s*)?Bearer\s+','').Trim($trimChars)
    $issue=Get-KeyProblem $raw
    if ($issue) {Write-Host $issue -ForegroundColor Yellow;Write-Host '没有保存，也没有发送请求。';exit 1}
    $clean=ConvertTo-SecureString -String $raw -AsPlainText -Force
    New-Item -ItemType Directory -Path $root -Force | Out-Null
    $temp=Join-Path $root ([guid]::NewGuid().ToString()+'.xml')
    [PSCredential]::new($provider,$clean) | Export-Clixml -LiteralPath $temp
    Move-Item -LiteralPath $temp -Destination $file -Force
    Write-Host '已由 Windows 加密保存。可回到 CS2Radar 设置页刷新状态，尚未验证供应商权限。' -ForegroundColor Green
} catch {
    Write-Host '本地保存失败，请检查输入和当前用户目录的写入权限。' -ForegroundColor Yellow
    exit 1
} finally {
    $raw=$null
    if ($secret) {$secret.Dispose()}
    if ($clean) {$clean.Dispose()}
}
