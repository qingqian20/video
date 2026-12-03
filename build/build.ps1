$ErrorActionPreference = 'Stop'
$root = 'D:\manage\video-hub'
$stage = Join-Path $root 'build\stage'
$out = Join-Path $root 'build\output'
$pyHome = 'C:\Users\Windows10\.workbuddy\binaries\python\versions\3.13.12'
$venvSite = Join-Path $root '.venv\Lib\site-packages'
$iscc = 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'

function Copy-Tree($src, $dst, $extra) {
    $a = @($src, $dst, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NC', '/NS')
    if ($extra) { $a += $extra }
    robocopy @a | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed: $src ($LASTEXITCODE)" }
}

Write-Host '[1/6] clean stage'
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage -Force | Out-Null
New-Item -ItemType Directory -Path $out -Force | Out-Null

Write-Host '[2/6] python runtime + site-packages'
Copy-Tree $pyHome (Join-Path $stage 'python')
Copy-Tree $venvSite (Join-Path $stage 'python\Lib\site-packages')

Write-Host '[3/6] app core'
Copy-Item (Join-Path $root 'app.py') $stage -Force
Copy-Item (Join-Path $root 'requirements.txt') $stage -Force -ErrorAction SilentlyContinue
Copy-Tree (Join-Path $root 'core') (Join-Path $stage 'core')
Copy-Tree (Join-Path $root 'static') (Join-Path $stage 'static')
Copy-Tree (Join-Path $root 'plugins') (Join-Path $stage 'plugins') @('/XD', '__pycache__')

Write-Host '[4/6] tools (skip _pkg, __pycache__, XMP setup exes)'
Copy-Tree (Join-Path $root 'tools') (Join-Path $stage 'tools') @('/XD', '_pkg', '__pycache__', '/XF', 'XMPSetup*.exe')
New-Item -ItemType Directory -Path (Join-Path $stage 'data') -Force | Out-Null

Write-Host '[5/6] launcher'
$vbs = @'
Option Explicit
Dim ws, fso, root, py, app, logf, cmd
Set ws = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
py = root & "\python\python.exe"
app = root & "\app.py"
If Not fso.FileExists(py) Then
    MsgBox "Python runtime not found: " & py, 16, "Video Hub"
    WScript.Quit 1
End If
If Not fso.FolderExists(root & "\data") Then fso.CreateFolder root & "\data"
logf = root & "\data\server.log"
ws.CurrentDirectory = root
cmd = """" & py & """ """ & app & """ > """ & logf & """ 2>&1"
ws.Run "cmd /c " & cmd, 0, False
WScript.Sleep 3000
ws.Run "http://127.0.0.1:8765", 1, False
'@
Set-Content -Path (Join-Path $stage 'start.vbs') -Value $vbs -Encoding Default

Write-Host '[6/6] compile installer with ISCC'
& $iscc (Join-Path $root 'build\VideoHub.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC failed: $LASTEXITCODE" }
Get-ChildItem $out | Select-Object Name, @{n='SizeMB';e={[math]::Round($_.Length/1MB,1)}}
