# Extract xunlei CDN links from XMP Chromium cache (ASCII only).
# XMP holds these cache blocks with FILE_SHARE_READ|WRITE, so open with the
# same share mode instead of a plain read.
$dir = Join-Path $env:APPDATA 'xmpclient\Cache\Cache_Data'
$out = "D:\manage\video-hub\data\xmp_links.txt"

$pats = @(
    'https://vod[\w.-]*xunlei\.com/download/\?fid=[^\x00"''\s\\]{20,400}',
    'https://[\w.-]*vip-lixian\.xunlei\.com/[^\x00"''\s\\]{10,400}',
    'https://api-pan\.xunlei\.com/drive/v1/[^\x00"''\s\\]{5,400}'
)

$enc = [System.Text.Encoding]::GetEncoding(28591)
$all = New-Object System.Collections.Generic.HashSet[string]

Get-ChildItem $dir -File -ErrorAction SilentlyContinue | ForEach-Object {
    $p = $_.FullName
    try {
        # Must include Delete in the share mode: XMP opened the block with
        # FILE_SHARE_READ|WRITE|DELETE, and Windows requires the new open to
        # allow every access others already hold.
        $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
        $fs = [System.IO.File]::Open($p, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, $share)
        $len = [int]$fs.Length
        $buf = New-Object byte[] $len
        $n = $fs.Read($buf, 0, $len)
        $fs.Dispose()
        $txt = $enc.GetString($buf, 0, $n)
        $hit = 0
        foreach ($pat in $pats) {
            foreach ($m in [regex]::Matches($txt, $pat)) {
                if ($all.Add($m.Value)) { $hit++ }
            }
        }
        if ($hit -gt 0) { "OK   $($_.Name)  +$hit" }
    } catch {
        "FAIL $($_.Name)  $($_.Exception.GetType().Name): $($_.Exception.Message)"
    }
}

$vod = @($all | Where-Object { $_ -match '/download/\?fid=' } | Sort-Object)
$oth = @($all | Where-Object { $_ -notmatch '/download/\?fid=' -and $_ -match 'vip-lixian' } | Sort-Object)
$api = @($all | Where-Object { $_ -match '^https://api-pan' -and $_ -match 'usage=PLAY' } | Sort-Object)

""
"=== vip-lixian download links: $($vod.Count) ==="
$vod | Select-Object -First 10 | ForEach-Object {
    $h = ($_ -split '/')[2]
    $fid = ($_ -split 'fid=')[1]
    "  $h  fid_len=$($fid.Length)"
}
""
"=== other vip-lixian: $($oth.Count) ==="
$oth | Select-Object -First 5 | ForEach-Object { "  " + $_.Substring(0, [Math]::Min(150, $_.Length)) }
""
"=== usage=PLAY api: $($api.Count) ==="
$api | Select-Object -First 5 | ForEach-Object { "  " + $_.Substring(0, [Math]::Min(165, $_.Length)) }

($vod + $oth + $api) | Set-Content -Path $out -Encoding utf8
""
"written -> $out"
