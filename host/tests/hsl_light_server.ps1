param([string]$Library,[string]$Directory,[int]$Port)
$ErrorActionPreference='Stop'
Add-Type -Path $Library
$server=New-Object HslCommunication.ModBus.ModbusTcpServer
$server.LocalAddress=[System.Net.IPAddress]::Loopback
$server.Station=1
$server.IsStringReverse=$false
$server.ServerStart($Port,$true)
try {
    [System.IO.File]::WriteAllText((Join-Path $Directory 'ready.json'),('{"port":'+$Port+',"pid":'+$PID+'}'))
    $last=''
    while (-not (Test-Path -LiteralPath (Join-Path $Directory 'stop'))) {
        $commandPath=Join-Path $Directory 'command.json'
        if (Test-Path -LiteralPath $commandPath) {
            $command=Get-Content -LiteralPath $commandPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($command.id -ne $last) {
                foreach ($write in $command.writes) {
                    if ($write.PSObject.Properties.Name -contains 'text') {
                        $result=$server.Write([string]$write.address,[string]$write.text,[System.Text.Encoding]::ASCII)
                    } else {
                        $result=$server.Write([string]$write.address,[byte[]]$write.bytes)
                    }
                    if (-not $result.IsSuccess) { throw $result.Message }
                }
                $read=$server.Read('19',[UInt16]4)
                $trigger=$server.Read('40',[UInt16]2)
                if (-not $read.IsSuccess -or -not $trigger.IsSuccess) { throw 'Hsl local read failed' }
                $answer=@{id=$command.id;targets=@($read.Content);trigger=@($trigger.Content)} | ConvertTo-Json -Compress
                [System.IO.File]::WriteAllText((Join-Path $Directory 'reply.json'),$answer)
                $last=$command.id
            }
        }
        Start-Sleep -Milliseconds 20
    }
} finally { $server.ServerClose() }
