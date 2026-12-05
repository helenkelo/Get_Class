param([Parameter(ValueFromRemainingArguments=$true)][string[]]$ToolArgs)
$ErrorActionPreference = 'Stop'
$python = if ($env:FORM_AUTOMATION_PYTHON) { $env:FORM_AUTOMATION_PYTHON } elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.venv/Scripts/python.exe')) { Join-Path $PSScriptRoot '.venv/Scripts/python.exe' } else { 'python' }
if (-not (Test-Path -LiteralPath $python)) { throw 'Set FORM_AUTOMATION_PYTHON to your Python interpreter.' }
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONPATH = Join-Path $PSScriptRoot 'src'
& $python -B -m form_automation @ToolArgs
exit $LASTEXITCODE
