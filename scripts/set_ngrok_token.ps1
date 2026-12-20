# Saves your ngrok authtoken into ngrok's own config file.
# The token is typed (pasted) here by you; it is not shown, logged or stored anywhere else.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\set_ngrok_token.ps1

$ngrok = Join-Path (Split-Path -Parent $PSScriptRoot) "tools\ngrok\ngrok.exe"
Write-Host ""
Write-Host "Copy the token from the ngrok page 'Your Authtoken' (copy button), then paste it below." -ForegroundColor Cyan
Write-Host "Paste with Ctrl+V or right-click; nothing is shown while you paste. Then press Enter." -ForegroundColor Cyan
$sec = Read-Host "ngrok authtoken" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try {
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim()
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $token) {
    Write-Host "Nothing was pasted. Run this again." -ForegroundColor Red
    exit 1
}
& $ngrok config add-authtoken $token
if ($LASTEXITCODE -eq 0) {
    Write-Host "Done. You can close this tab." -ForegroundColor Green
} else {
    Write-Host "ngrok did not accept it. Copy the token again and re-run." -ForegroundColor Red
}
