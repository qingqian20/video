# Watch what XMP (迅雷影音) actually does when the user opens a cloud video.
# ASCII-only output so no encoding issues. Writes one line per ~1.3s.
param(
    [int]$Seconds = 240,
    [string]$Log = "D:\manage\video-hub\data\logs\xmp_watch.log"
)

$start = Get-Date
$end = $start.AddSeconds($Seconds)

"=== watch start $($start.ToString('HH:mm:ss.fff')) ===" | Out-File -FilePath $Log -Encoding utf8
$prevDns = @{}
$seen = @{}

while ((Get-Date) -lt $end) {
    $t = (Get-Date).ToString('HH:mm:ss.fff')
    $procs = @(Get-Process | Where-Object { $_.ProcessName -match 'xmp' })

    $cnt = $procs.Count
    $titles = ($procs | Where-Object { $_.MainWindowTitle } | ForEach-Object { "$($_.Id):$($_.MainWindowTitle)" }) -join ' ; '
    $reads = ($procs | ForEach-Object { "$($_.Id)=$([math]::Round($_.ReadTransferCount / 1MB, 1))MB" }) -join ','

    $conns = @()
    foreach ($p in $procs) {
        $c = Get-NetTCPConnection -OwningProcess $p.Id -ErrorAction SilentlyContinue |
             Where-Object { $_.RemoteAddress -notmatch '^(127\.|0\.0\.0\.0|::$)' }
        foreach ($x in $c) { $conns += "$($p.Id)>$($x.RemoteAddress):$($x.RemotePort)" }
    }
    $conns = (($conns | Sort-Object -Unique) -join ',')

    $fg = (Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } |
           ForEach-Object { "$($_.Id):$($_.MainWindowTitle)" }) -join ' ; '

    "$t | n=$cnt | titles=$titles | reads=$reads | conn=$conns | fg=$fg" | Out-File $Log -Append -Encoding utf8

    # DNS cache: only newly appeared entries, to see which CDN host XMP resolves.
    try {
        $dns = Get-DnsClientCache -ErrorAction SilentlyContinue |
               Where-Object { $_.Entry -match 'xunlei|thunder|vod|cdn|xl\d|pan' }
        foreach ($d in $dns) {
            $key = "$($d.Entry)=$($d.Data)"
            if (-not $prevDns.ContainsKey($key)) {
                $prevDns[$key] = 1
                "$t | DNS $key" | Out-File $Log -Append -Encoding utf8
            }
        }
    } catch { }

    # Newly touched files under %APPDATA%\Xmp (cache / playlist / db).
    try {
        $root = Join-Path $env:APPDATA 'Xmp'
        if (Test-Path $root) {
            Get-ChildItem $root -Recurse -File -ErrorAction SilentlyContinue |
                Where-Object { $_.LastWriteTime -gt $start -and -not $seen.ContainsKey($_.FullName) } |
                ForEach-Object {
                    $seen[$_.FullName] = 1
                    "$t | FILE $($_.Length)B $($_.FullName)" | Out-File $Log -Append -Encoding utf8
                }
        }
    } catch { }

    Start-Sleep -Milliseconds 1000
}

"=== watch end $((Get-Date).ToString('HH:mm:ss.fff')) ===" | Out-File $Log -Append -Encoding utf8
