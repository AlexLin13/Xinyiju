# 找到并排的产品目录，用它自带的 Python 跑 模拟.py。只给这一个进程放开脚本执行，不改电脑的设置。
param([Parameter(Mandatory = $true)][string]$Verb, [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$words = @{ start = '开'; reset = '复位'; play = '剧本'; release = '放行'; ledger = '对账'; quit = '退出'; disk = '磁盘'; again = '再开'; apart = '开'; look = '看'; keep = '存初态' }
$here = Split-Path -Parent $PSScriptRoot
$product = if ($env:BONFIRE_PRODUCT) { @(Get-Item -LiteralPath $env:BONFIRE_PRODUCT) } else {
    @(Get-ChildItem -LiteralPath (Split-Path -Parent $here) -Directory | Where-Object { $_.FullName -ne $here -and (Test-Path -LiteralPath (Join-Path $_.FullName '启动.json')) }) }
if ($product.Count -ne 1) { Write-Host "要正好一个产品目录和“模拟”并排，现在找到 $($product.Count) 个。"; exit 1 }
$python = Join-Path $product[0].FullName '运行环境\python.exe'
$env:PYTHONDONTWRITEBYTECODE = '1'; $env:PYTHONIOENCODING = 'utf-8'
$ask = @('-I', '-B', (Join-Path $PSScriptRoot '模拟.py'), '--产品', $product[0].FullName, $words[$Verb]) + @(if ($Verb -eq 'apart') { '--独立' }) + @($Rest | Where-Object { $_ })
& $python @ask
exit $LASTEXITCODE
