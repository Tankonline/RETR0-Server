# RETR0 phone: set up a real Android device (for example the SHIELD K1) to play over Wi-Fi against this PC.
#
#   .\phone.ps1 list                    USB devices adb sees (the emulator is left out)
#   .\phone.ps1 status [-Serial <id>]   what is set up on the device
#   .\phone.ps1 setup  [-Serial <id>] [-NoStart]
#                                       full setup; every step is checked first and skipped when already done:
#                                         1. game not installed: install the original 14.0.1 APK
#                                         2. swap the game APK for the RETR0 LAN client, in place (keeps all game data)
#                                         3. point the multiplayer server names in /system/etc/hosts at this PC
#                                         4. game files not unpacked yet: start the game once and wait for them
#                                         5. copy the server's edited res.zip into the game's files
#                                         6. start the game, wait until it reaches this server, copy its RETR0 username
#                                            to the server (leaderboards); -NoStart skips this step
#   .\phone.ps1 undo   [-Serial <id>]   put back the device's original APK, hosts file and res.zip
#   .\phone.ps1 save-backup [-Serial <id>]
#                                       copy the game's save (doc\ and .depot\*.2.dat.bak) to backups\phone_<serial>\saves\
#   .\phone.ps1 save-import -From <file|folder|.tar|emulator> [-Serial <id>]
#                                       put a save on the device: a backup .tar, a doc folder, *.2.dat files, or
#                                       "emulator" for the emulator's current save. The device's own save is backed up
#                                       first (backups\save_editor). Uses tools\save_editor\retr0_save_tool.py, which
#                                       checks every file is an RR3 save before copying it.
#
# Needs root through adb: `adb root` (LineageOS and other builds with root for adb) or `su`, and the device on the same
# Wi-Fi/LAN as this PC. Copies of the originals go to backups\phone_<serial>.
# Online play also needs the server running with LAN mode and the firewall rules from OVERVIEW.md.
param(
    [Parameter(Mandatory = $true)][ValidateSet("list", "status", "setup", "undo", "save-backup", "save-import")][string]$Command,
    [string]$Serial,
    [switch]$NoStart,
    [string]$From
)

$ErrorActionPreference = "Stop"
$Pkg = "com.ea.games.r3_row"
$ApkDir = Join-Path $PSScriptRoot "client\apk"
$LanClient = "rr3_14.0.1_retr0_lan_client.apk"
$Original = "rr3_14.0.1_original.apk"
$ResZip = Join-Path $PSScriptRoot "client\res.zip"
$MpHosts = @("0037-mp6.cloudcell.com", "0037-mp3.cloudcell.com", "be01prr3mp01.cloudcell.com")
$HostsTag = "# RETR0 online multiplayer: master-server names -> the RETR0 server PC"
$Tmp = "/data/local/tmp"

function Get-Phones {
    @(adb devices -l | Select-Object -Skip 1 | Where-Object { $_ -match "^(\S+)\s+device\b" -and $_ -notmatch "^emulator-" } |
        ForEach-Object {
            $m = if ($_ -match "model:(\S+)") { $Matches[1] } else { "?" }
            [pscustomobject]@{ Serial = ($_ -split "\s+")[0]; Model = $m }
        })
}

if ($Command -eq "list") {
    $p = Get-Phones
    if (-not $p) { Write-Host "No phone or tablet on USB (only devices with USB debugging allowed are listed)."; exit 0 }
    foreach ($d in $p) { Write-Host ("{0}  {1}" -f $d.Serial, $d.Model) }
    exit 0
}

if (-not $Serial) {
    $p = Get-Phones
    if ($p.Count -eq 0) { throw "No phone or tablet on USB. Plug it in, allow USB debugging, then try again." }
    if ($p.Count -gt 1) { throw "Several devices are connected; choose one with -Serial: $(($p | ForEach-Object Serial) -join ', ')" }
    $Serial = $p[0].Serial
}
$env:ANDROID_SERIAL = $Serial
$Backup = Join-Path $PSScriptRoot "backups\phone_$Serial"
$StateFile = Join-Path $Backup "state.json"

function Sh([string]$cmd) { return (adb shell $cmd) }
# adb prints transfer progress on stderr; keep it out of the output and check the exit code instead.
function Copy-To([string]$local, [string]$remote) { cmd /c "adb push `"$local`" `"$remote`" >nul 2>&1"; if ($LASTEXITCODE -ne 0) { throw "adb push failed: $local" } }
function Copy-From([string]$remote, [string]$local) { cmd /c "adb pull `"$remote`" `"$local`" >nul 2>&1"; if ($LASTEXITCODE -ne 0) { throw "adb pull failed: $remote" } }
function Get-Sha([string]$path) { return (Get-FileHash $path -Algorithm SHA256).Hash.ToLower() }
function Get-Known {
    $k = @{}
    foreach ($f in Get-ChildItem $ApkDir -Filter *.apk) { $k[(Get-Sha $f.FullName)] = $f.Name }
    return $k
}

# Root: `adb root` if the build allows it, else su. Root commands go through a pushed script file, so no quoting
# problems between PowerShell, adb and the device shell.
$script:RootMode = $null
function Get-Root {
    if ($script:RootMode) { return }
    if ((Sh "id -u").Trim() -eq "0") { $script:RootMode = "adb"; return }
    adb root 2>&1 | Out-Null
    Start-Sleep -Seconds 2
    adb wait-for-device
    if ((Sh "id -u").Trim() -eq "0") { $script:RootMode = "adb"; return }
    if (((Sh "su 0 id -u 2>/dev/null") -join "").Trim() -eq "0") { $script:RootMode = "su"; return }
    throw "No root on this device: enable root for adb (developer options) or install su, then try again."
}
function Root([string]$script) {
    Get-Root
    $local = Join-Path $env:TEMP "retr0_phone.sh"
    [IO.File]::WriteAllText($local, "set -e`n" + $script.Replace("`r`n", "`n") + "`n", (New-Object Text.UTF8Encoding $false))
    Copy-To $local "$Tmp/retr0_phone.sh"
    $run = if ($script:RootMode -eq "adb") { "sh $Tmp/retr0_phone.sh" } else { "su 0 sh $Tmp/retr0_phone.sh" }
    $out = adb shell "$run; echo RETR0_EXIT=`$?"
    Remove-Item $local
    $code = ($out | Where-Object { $_ -match "^RETR0_EXIT=" } | Select-Object -Last 1) -replace "RETR0_EXIT=", ""
    $text = @($out | Where-Object { $_ -notmatch "^RETR0_EXIT=" })
    if ($code -ne "0") { throw "device command failed: $($text -join ' ')" }
    return $text
}

function Get-BaseApk {
    $p = (Sh "pm path $Pkg") | Select-Object -First 1
    if (-not $p) { throw "$Pkg is not installed on $Serial" }
    return $p.Trim().Substring(8)
}
# The game's files: primary storage is /data/media/0, or /mnt/expand/<uuid>/media/0 on adopted storage.
function Get-ApkFilesDir {
    $uuid = ((Sh "sm get-primary-storage-uuid") -join "").Trim()
    $root = if ($uuid -and $uuid -ne "null" -and $uuid -notmatch "primary") { "/mnt/expand/$uuid/media/0" } else { "/data/media/0" }
    return "$root/Android/data/$Pkg/files/apk"
}
# This PC's address on the device's Wi-Fi network.
function Get-PcAddress {
    $dev = ((Sh "ip -4 -o addr show wlan0") -join " ")
    if ($dev -notmatch "inet (\d+\.\d+\.\d+)\.\d+") { throw "The device has no Wi-Fi address; connect it to the same network as this PC." }
    $net = $Matches[1]
    $pc = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -like "$net.*" } | Select-Object -First 1
    if (-not $pc) { throw "This PC has no address on the device's network $net.x; put both on the same Wi-Fi/LAN." }
    return $pc.IPAddress
}
function Read-State { if (Test-Path $StateFile) { return (Get-Content $StateFile -Raw | ConvertFrom-Json) } return $null }
function Save-State($s) {
    New-Item -ItemType Directory -Force $Backup | Out-Null
    $s | ConvertTo-Json | Set-Content -Encoding utf8 $StateFile
}

function Show-Status {
    $model = ((Sh "getprop ro.product.model") -join "").Trim()
    $abi = ((Sh "getprop ro.product.cpu.abi") -join "").Trim()
    $ver = ((Sh "getprop ro.build.version.release") -join "").Trim()
    Write-Host "Device: $model ($Serial), Android $ver, $abi"
    $base = Get-BaseApk
    $sha = ((Sh "sha256sum '$base'") -split "\s+")[0]
    $name = (Get-Known)[$sha]; if (-not $name) { $name = "unknown APK (not one of client\apk)" }
    $ok1 = $name -eq $LanClient
    Write-Host ("[{0}] Game APK: {1}" -f ($(if ($ok1) { "ok" } else { "--" })), $name)
    $hosts = (Sh "cat /system/etc/hosts") -join "`n"
    $pcIp = $null; try { $pcIp = Get-PcAddress } catch { Write-Host "[--] $($_.Exception.Message)" }
    $missing = if (-not $pcIp) { $MpHosts } else { @($MpHosts | Where-Object { $hosts -notmatch ("(?m)^" + [regex]::Escape($pcIp) + "\s+" + [regex]::Escape($_) + "\s*$") }) }
    $ok2 = $pcIp -and $missing.Count -eq 0
    Write-Host ("[{0}] Multiplayer names -> this PC ({1}): {2}" -f ($(if ($ok2) { "ok" } else { "--" })), $pcIp,
        $(if ($ok2) { "all 3 set" } else { "missing " + ($missing -join ", ") }))
    Get-Root
    $dir = Get-ApkFilesDir
    $md5 = ((Root "md5sum '$dir/res.zip' 2>/dev/null || true") -split "\s+")[0]
    $want = (Get-FileHash $ResZip -Algorithm MD5).Hash.ToLower()
    $ok3 = $md5 -eq $want
    Write-Host ("[{0}] res.zip: {1}" -f ($(if ($ok3) { "ok" } else { "--" })),
        $(if ($ok3) { "the server's edited copy" } elseif (-not $md5) { "not there yet (start the game once)" } else { "not the server's copy ($md5)" }))
    $lan = @(Get-NetTCPConnection -LocalPort 8780 -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -ne "127.0.0.1" })
    Write-Host ("[{0}] Server LAN mode: {1}" -f ($(if ($lan) { "ok" } else { "--" })),
        $(if ($lan) { "on" } else { "off - start the server with LAN mode (retr0_server.cmd start -WithSync -Lan)" }))
    if ($ok1 -and $ok2 -and $ok3) { Write-Host "Phone is set up." } else { Write-Host "Run setup to do the missing steps." }
}

function Set-Apk([string]$local, [string]$label) {
    $base = Get-BaseApk
    $mtime = [long]((Root "stat -c %Y '$base'") -join "").Trim()
    $stamp = [DateTimeOffset]::FromUnixTimeSeconds($mtime).UtcDateTime.ToString("yyyyMMddHHmm.ss")
    Sh "am force-stop $Pkg" | Out-Null
    Write-Host "  copying $label to the device..."
    Copy-To $local "$Tmp/retr0_swap.apk"
    # Keep the installed file's owner, mode, SELinux label and time; Android 8's touch needs -t, not -d @epoch.
    Root @"
cp $Tmp/retr0_swap.apk '$base'
chown system:system '$base'
chmod 644 '$base'
restorecon '$base'
TZ=UTC touch -t $stamp '$base'
rm $Tmp/retr0_swap.apk
"@ | Out-Null
    $sha = ((Sh "sha256sum '$base'") -split "\s+")[0]
    if ($sha -ne (Get-Sha $local)) { throw "copy check failed: device $sha" }
    Sh "cmd package compile -f -m verify $Pkg" | Out-Host
    Write-Host "  installed in place: $label"
}

function Set-Hosts([string[]]$lines) {
    $local = Join-Path $env:TEMP "retr0_hosts"
    [IO.File]::WriteAllText($local, (($lines -join "`n").TrimEnd() + "`n"), (New-Object Text.UTF8Encoding $false))
    Copy-To $local "$Tmp/retr0_hosts"
    Remove-Item $local
    Root @"
mount -o rw,remount /system 2>/dev/null || mount -o rw,remount /
cp $Tmp/retr0_hosts /system/etc/hosts
chmod 644 /system/etc/hosts
restorecon /system/etc/hosts
rm $Tmp/retr0_hosts
mount -o ro,remount /system 2>/dev/null || mount -o ro,remount / 2>/dev/null || true
"@ | Out-Null
}

function Test-Unpacked([string]$dir) { return ((Root "[ -f '$dir/checksum.md5' ] && [ -f '$dir/res.zip' ] && echo yes || true") -join "").Trim() -eq "yes" }

function Start-Game {
    Sh "input keyevent KEYCODE_WAKEUP" | Out-Null
    Sh "am force-stop $Pkg" | Out-Null
    Sh "monkey -p $Pkg -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1" | Out-Null
}

# Start the game and wait until the server's player list shows this device (its Wi-Fi address) as just seen. Then copy
# the game's RETR0 username (doc/retr0_username.txt) to the server, as client.ps1 play does for the emulator.
function Start-AndCheck {
    $dev = ((Sh "ip -4 -o addr show wlan0") -join " ")
    $ip = if ($dev -match "inet (\d+\.\d+\.\d+\.\d+)") { $Matches[1] } else { $null }
    $admin = "http://127.0.0.1:8781/retr0/admin"
    $t0 = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - 2
    Write-Host "6. Starting the game; waiting for it to reach this server from $ip..."
    Start-Game
    $me = $null; $until = (Get-Date).AddSeconds(90)
    while (-not $me -and (Get-Date) -lt $until) {
        Start-Sleep -Seconds 3
        try { foreach ($p in (Invoke-RestMethod "$admin/players" -TimeoutSec 5)) { if ($p.address -eq $ip -and $p.last_seen -ge $t0) { $me = $p } } }
        catch { Write-Host "   The sync service does not answer: start the server with sync and LAN mode."; return }
    }
    if (-not $me) {
        Write-Host "   NOT REACHED: no request from $ip within 90 s. Check the server runs with LAN mode, the firewall allows TCP 8780 and UDP 8799 from the network, and the device's screen is on."
        return
    }
    Write-Host "   Connected: the server saw $ip ($($me.model))."
    try {
        $name = ((Sh "cat /sdcard/Android/data/$Pkg/files/doc/retr0_username.txt 2>/dev/null") -join "").Trim()
        if ($name -and -not ($me.username -ceq $name)) {
            Invoke-RestMethod -Method Post "$admin/username?to=$($me.key)&name=$([uri]::EscapeDataString($name))" -TimeoutSec 5 | Out-Null
            Write-Host "   Leaderboard name set to $name."
        } elseif (-not $name) { Write-Host "   No RETR0 username set in the game yet (Settings > Enter Racing Code)." }
    } catch { Write-Host "   Could not copy the username: $($_.Exception.Message)" }
}

function Set-ResZip([string]$local) {
    $dir = Get-ApkFilesDir
    $own = ((Root "stat -c '%u:%g %a' '$dir/res.zip'") -join "").Trim() -split " "
    Copy-To $local "$Tmp/retr0_res.zip"
    Root @"
cp $Tmp/retr0_res.zip '$dir/res.zip'
chown $($own[0]) '$dir/res.zip'
chmod $($own[1]) '$dir/res.zip'
restorecon '$dir/res.zip'
rm $Tmp/retr0_res.zip
"@ | Out-Null
    $md5 = ((Root "md5sum '$dir/res.zip'") -split "\s+")[0]
    if ($md5 -ne (Get-FileHash $local -Algorithm MD5).Hash.ToLower()) { throw "res.zip copy check failed" }
}

# The save tool prints one JSON object; show it as plain lines.
function Invoke-SaveTool([string[]]$toolArgs) {
    $py = Join-Path $PSScriptRoot "python\Scripts\python.exe"
    $tool = Join-Path $PSScriptRoot "tools\save_editor\retr0_save_tool.py"
    $json = & $py -I $tool --root $PSScriptRoot --serial $Serial @toolArgs
    $r = ($json | Select-Object -Last 1) | ConvertFrom-Json
    if (-not $r.ok) { throw $r.error }
    return $r
}

switch ($Command) {
    "status" { Show-Status }

    "save-backup" {
        $r = Invoke-SaveTool @("backup", "--out", (Join-Path $Backup "saves"))
        Write-Host "Save backed up: $($r.backup)"
        Write-Host "  files: $($r.files -join ', ')"
    }

    "save-import" {
        if (-not $From) { throw "Say where the save comes from: -From <file, folder or .tar>, or -From emulator" }
        $src = if ($From -eq "emulator") {
            $emu = @(adb devices | Where-Object { $_ -match "^(emulator-\S+)\s+device$" } | ForEach-Object { $Matches[1] }) | Select-Object -First 1
            if (-not $emu) { throw "The emulator is not running." }
            "device:$emu"
        } else { (Resolve-Path $From).Path }
        $r = Invoke-SaveTool @("install", $src)
        Write-Host "Save copied to $Serial from $From"
        Write-Host "  files: $($r.pushed -join ', ')"
        Write-Host "  the device's previous save: $($r.device_backup)"
        Write-Host "Start the game to load it."
    }

    "setup" {
        Get-Root
        New-Item -ItemType Directory -Force $Backup | Out-Null
        $state = Read-State; if (-not $state) { $state = [pscustomobject]@{ original_apk = $null } }

        # 1. installed?
        if (-not ((Sh "pm path $Pkg") | Select-Object -First 1)) {
            Write-Host "1. Game not installed: installing $Original (this takes a minute)..."
            adb install (Join-Path $ApkDir $Original) | Out-Host
            if ($LASTEXITCODE -ne 0) { throw "adb install of $Original failed" }
            if (-not $state.original_apk) { $state.original_apk = $Original; Save-State $state }
        } else { Write-Host "1. Game installed." }

        # 2. APK
        $local = Join-Path $ApkDir $LanClient
        $base = Get-BaseApk
        $sha = ((Sh "sha256sum '$base'") -split "\s+")[0]
        $known = Get-Known
        if ($known[$sha] -eq $LanClient) { Write-Host "2. APK: already the RETR0 LAN client." }
        else {
            Write-Host "2. APK: $(if ($known[$sha]) { $known[$sha] } else { 'unknown APK' }) -> RETR0 LAN client"
            if (-not $state.original_apk) {
                if ($known[$sha] -and $known[$sha] -notlike "rr3_14.0.1_retr0_*") { $state.original_apk = $known[$sha] }
                elseif (-not $known[$sha]) {
                    Write-Host "  saving the device's own APK to $Backup\base.apk"
                    Copy-From $base (Join-Path $Backup "base.apk")
                    $state.original_apk = "base.apk"
                }
                Save-State $state
            }
            Set-Apk $local $LanClient
        }

        # 3. hosts
        $pcIp = Get-PcAddress
        $hosts = @(Sh "cat /system/etc/hosts")
        if (-not (Test-Path (Join-Path $Backup "hosts"))) {
            $orig = @(Root "cat /system/etc/hosts.retr0_backup 2>/dev/null || cat /system/etc/hosts")
            [IO.File]::WriteAllText((Join-Path $Backup "hosts"), (($orig -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
        }
        Root "[ -f /system/etc/hosts.retr0_backup ] || { mount -o rw,remount /system 2>/dev/null || mount -o rw,remount /; cp -p /system/etc/hosts /system/etc/hosts.retr0_backup; mount -o ro,remount /system 2>/dev/null || true; }" | Out-Null
        $kept = @($hosts | Where-Object { $l = $_; -not ($l -match "^# RETR0 online multiplayer") -and -not ($MpHosts | Where-Object { $l -match ("\s" + [regex]::Escape($_) + "\s*$") }) })
        $new = $kept + @($HostsTag) + @($MpHosts | ForEach-Object { "$pcIp    $_" })
        if ((($hosts -join "`n").Trim()) -eq (($new -join "`n").Trim())) { Write-Host "3. Multiplayer names: already point at $pcIp." }
        else { Set-Hosts $new; Write-Host "3. Multiplayer names -> $pcIp (original kept as /system/etc/hosts.retr0_backup)" }

        # 4. unpacked? The game unpacks res.zip on its first start and wipes files/apk while checksum.md5 is missing,
        # so the edited copy can only go in after that.
        $dir = Get-ApkFilesDir
        if (-not (Test-Unpacked $dir)) {
            Write-Host "4. Game files not unpacked yet: starting the game once..."
            Start-Game
            $until = (Get-Date).AddSeconds(150)
            while (-not (Test-Unpacked $dir) -and (Get-Date) -lt $until) { Start-Sleep -Seconds 3 }
            Sh "am force-stop $Pkg" | Out-Null
            if (-not (Test-Unpacked $dir)) { throw "The game did not unpack its files within 150 s. Open it on the device once, close it, then run setup again." }
            Write-Host "   unpacked."
        } else { Write-Host "4. Game files unpacked." }

        # 5. res.zip
        $have = ((Root "md5sum '$dir/res.zip'") -split "\s+")[0]
        $want = (Get-FileHash $ResZip -Algorithm MD5).Hash.ToLower()
        if ($have -eq $want) { Write-Host "5. res.zip: already the server's edited copy." }
        else {
            if (-not (Test-Path (Join-Path $Backup "res.zip"))) {
                Root "cp '$dir/res.zip' $Tmp/retr0_res_orig.zip; chmod 644 $Tmp/retr0_res_orig.zip" | Out-Null
                Copy-From "$Tmp/retr0_res_orig.zip" (Join-Path $Backup "res.zip")
                Root "rm $Tmp/retr0_res_orig.zip" | Out-Null
            }
            Set-ResZip $ResZip
            Write-Host "5. res.zip: copied the server's edited copy (original kept in $Backup)"
        }

        # 6. start and check the connection
        if ($NoStart) { Write-Host "6. Start: skipped (-NoStart)." }
        else { Start-AndCheck }
        Write-Host ""
        Show-Status
    }

    "undo" {
        Get-Root
        $state = Read-State
        $apk = if ($state -and $state.original_apk -eq "base.apk") { Join-Path $Backup "base.apk" }
               elseif ($state -and $state.original_apk) { Join-Path $ApkDir $state.original_apk }
               else { Join-Path $ApkDir $Original }
        Write-Host "1. APK -> $(Split-Path $apk -Leaf)"
        Set-Apk $apk (Split-Path $apk -Leaf)
        $saved = Join-Path $Backup "hosts"
        if (Test-Path $saved) { Set-Hosts @(Get-Content $saved); Write-Host "2. hosts file restored from $saved" }
        else { Write-Host "2. hosts: no saved copy in $Backup; left as it is" }
        $res = Join-Path $Backup "res.zip"
        if (Test-Path $res) { Set-ResZip $res; Write-Host "3. res.zip restored from $res" }
        else { Write-Host "3. res.zip: no saved copy in $Backup; left as it is" }
    }
}
