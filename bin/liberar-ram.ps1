# [Nau] Libera RAM y limpia temporales. Lo llama vigilante.ps1 cada 2 minutos
# (también 3 minutos después de iniciar sesión).
# 1. MCP huérfanos: cierra los servidores MCP (chrome-devtools, whatsapp, playwright,
#    fal-ai, n8n) cuya sesión de Claude ya no existe.
# 2. Modelo de Escriba: si su llama-server (~4 GB) lleva 10 min sin usar la CPU, lo cierra.
#    Escriba solo pierde ese modelo; la transcripción (Parakeet) no se toca.
# 3. Temporales: una vez al día borra de %TEMP% lo que tenga más de 7 días.
# 4. [01/12/2026] Niveles según la memoria comprometida libre (lo que colgaba el PC):
#    nivel 1 (< 4 GB): cierra ya el modelo de Escriba si no está dictando.
#    nivel 2 (< 2 GB): además cierra Docker Desktop y WSL si no hay ningún flujo de n8n
#                      en marcha, y avisa por Telegram (bot Claudio).
#    nivel 3 (< 1 GB, o CPU > 90 % durante 5 min): avisa con los 5 procesos que más gastan.
#    Nunca cierra Jarvis, VMs/VirtualBox, WhatsApp compartido, Motor, PostgreSQL, Claude ni Chrome.
#    Avisos: como mucho uno cada 30 min (salvo que el nivel suba).
# Registro: ..\data\liberar-ram.log   Estado: ..\data\liberar-ram.json
# Pruebas: -SimularLibreGB 1.5 -SimularCpu 95 -Simulacro (no cierra nada, solo registra)

param(
    [double]$SimularLibreGB = -1,
    [int]$SimularCpu = -1,
    [switch]$Simulacro
)

$ErrorActionPreference = 'Stop'
$data = Join-Path (Split-Path -Parent $PSScriptRoot) 'data'
$logFile = Join-Path $data 'liberar-ram.log'
$stateFile = Join-Path $data 'liberar-ram.json'
# [Nau] 04/12/2026: relativa a la carpeta de proyectos (sin ruta personal, por el repo publico)
$telegramEnv = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'n8n\local\claudio.env'
$dockerCli = 'C:\Program Files\Docker\Docker\resources\bin\docker.exe'
$MCP_PATTERN = 'chrome-devtools-mcp|whatsapp-mcp-ts|@playwright/mcp|fal-ai-mcp-server|fal-mcp-server|n8n-mcp'
# [Nau] 20/11/2026: el servidor compartido de WhatsApp (tarea "WhatsApp MCP compartido")
# no cuelga de ninguna sesion de Claude a proposito: no es un huerfano, no se cierra.
$MCP_KEEP_PATTERN = '--compartido'
# Procesos que usan n8n/Docker ahora mismo: si hay alguno, Docker no se cierra
$N8N_BUSY_PATTERN = 'n8n\\local\\|n8n_flujos\.py|motor-diario'
$ESCRIBA_IDLE_MINUTES = 10
$TEMP_MAX_AGE_DAYS = 7
$LEVEL1_GB = 4
$LEVEL2_GB = 2
$LEVEL3_GB = 1
$CPU_HIGH_PERCENT = 90
$CPU_HIGH_MINUTES = 5
$NOTIFY_COOLDOWN_MINUTES = 30

function Write-Log([string]$message) {
    $prefix = if ($Simulacro) { '[simulacro] ' } else { '' }
    Add-Content -Path $logFile -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $prefix$message" -Encoding utf8
}

function Read-State {
    try { return Get-Content $stateFile -Raw | ConvertFrom-Json } catch { return [pscustomobject]@{} }
}

# ¿Cuelga este proceso (por la cadena de padres) de una sesión de Claude viva?
function Test-HasClaudeAncestor($proc, $byId) {
    $current = $proc
    foreach ($level in 1..8) {
        $parent = $byId[[int]$current.ParentProcessId]
        # Padre muerto, o PID reutilizado por un proceso más nuevo que el hijo
        if (-not $parent -or $parent.CreationDate -gt $current.CreationDate) { return $false }
        if ($parent.Name -eq 'claude.exe' -or $parent.Name -eq 'Code.exe') { return $true }
        $current = $parent
    }
    return $true  # cadena muy larga: ante la duda, no se toca
}

function Stop-OrphanMcp($all) {
    $byId = @{}
    foreach ($p in $all) { $byId[[int]$p.ProcessId] = $p }
    $orphans = @($all | Where-Object {
        $_.Name -in @('node.exe', 'cmd.exe') -and ([string]$_.CommandLine) -match $MCP_PATTERN -and
        ([string]$_.CommandLine) -notmatch $MCP_KEEP_PATTERN -and
        -not (Test-HasClaudeAncestor $_ $byId)
    })
    if ($orphans.Count -eq 0) { return }
    $mb = [math]::Round(($orphans | Measure-Object WorkingSetSize -Sum).Sum / 1MB)
    if (-not $Simulacro) {
        $orphans | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Write-Log "MCP huérfanos cerrados: $($orphans.Count) procesos (~$mb MB)"
}

# Con $urgent (nivel 1 o más) basta con que no haya usado CPU desde la vuelta anterior
function Stop-IdleEscribaModel($state, [bool]$urgent) {
    $llama = Get-Process llama-server -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -like '*com.escriba.app*' } | Select-Object -First 1
    if (-not $llama) { return $null }
    $now = Get-Date
    $previous = $state.escriba
    $isSame = $previous -and $previous.pid -eq $llama.Id
    $isIdle = $isSame -and ($llama.CPU - $previous.cpu) -lt 1
    $since = if ($isIdle) { [datetime]$previous.since } else { $now }
    $idleLongEnough = ($now - $since).TotalMinutes -ge $ESCRIBA_IDLE_MINUTES
    if ($idleLongEnough -or ($urgent -and $isIdle)) {
        $mb = [math]::Round($llama.WorkingSet64 / 1MB)
        if (-not $Simulacro) { Stop-Process -Id $llama.Id -Force -ErrorAction SilentlyContinue }
        $why = if ($idleLongEnough) { "sin usar $ESCRIBA_IDLE_MINUTES min" } else { 'sin usar y con poca memoria' }
        Write-Log "Modelo de Escriba ${why}: cerrado (~$mb MB)"
        $script:actions += "Escriba cerrado (~$mb MB)"
        return $null
    }
    return [pscustomobject]@{ pid = $llama.Id; cpu = $llama.CPU; since = $since.ToString('o') }
}

function Clear-OldTemp($state) {
    $today = (Get-Date).ToString('yyyy-MM-dd')
    if ($state.tempCleaned -eq $today) { return $state.tempCleaned }
    $limit = (Get-Date).AddDays(-$TEMP_MAX_AGE_DAYS)
    $files = @(Get-ChildItem $env:TEMP -Recurse -File -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt $limit })
    $freed = 0
    foreach ($f in $files) {
        try { if (-not $Simulacro) { Remove-Item $f.FullName -Force -ErrorAction Stop }; $freed += $f.Length } catch {}
    }
    Write-Log "Temporales de más de $TEMP_MAX_AGE_DAYS días: $([math]::Round($freed / 1MB)) MB borrados"
    return $today
}

function Get-FreeCommitGB {
    if ($SimularLibreGB -ge 0) { return $SimularLibreGB }
    $os = Get-CimInstance Win32_OperatingSystem
    return [math]::Round($os.FreeVirtualMemory / 1MB, 1)
}

function Get-CpuPercent {
    if ($SimularCpu -ge 0) { return $SimularCpu }
    $samples = foreach ($i in 1..3) {
        (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime
        Start-Sleep -Milliseconds 700
    }
    return [int](($samples | Measure-Object -Average).Average)
}

# Devuelve la hora desde la que la CPU va alta (o $null) y si ya lleva los 5 min
function Get-CpuStatus($state, [int]$cpu) {
    if ($cpu -lt $CPU_HIGH_PERCENT) { return @{ since = $null; sustained = $false } }
    $since = if ($state.cpuHighSince) { [datetime]$state.cpuHighSince } else { Get-Date }
    $sustained = ((Get-Date) - $since).TotalMinutes -ge $CPU_HIGH_MINUTES
    return @{ since = $since.ToString('o'); sustained = $sustained }
}

function Test-N8nBusy {
    $busyTasks = @(Get-ScheduledTask -TaskName 'n8n*' -ErrorAction SilentlyContinue |
        Where-Object { $_.State -eq 'Running' })
    $busyScripts = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'powershell%' OR Name LIKE 'python%' OR Name = 'pwsh.exe'" |
        Where-Object { ([string]$_.CommandLine) -match $N8N_BUSY_PATTERN })
    return ($busyTasks.Count + $busyScripts.Count) -gt 0
}

function Stop-DockerAndWsl {
    $docker = Get-Process 'Docker Desktop', 'com.docker.backend' -ErrorAction SilentlyContinue
    if (-not $docker) { return }
    if (Test-N8nBusy) {
        Write-Log 'Poca memoria, pero hay un flujo de n8n en marcha: Docker se queda abierto'
        return
    }
    if (-not $Simulacro) {
        & $dockerCli desktop stop *> $null
        if ($LASTEXITCODE -ne 0) { $docker | Stop-Process -Force -ErrorAction SilentlyContinue }
        wsl.exe --terminate docker-desktop *> $null
    }
    # WSL entero solo si no queda ninguna terminal de WSL abierta (Ubuntu, Kali...)
    $wslShells = @(Get-CimInstance Win32_Process -Filter "Name = 'wsl.exe' OR Name = 'wslhost.exe'" |
        Where-Object { ([string]$_.CommandLine) -notmatch 'docker-desktop' })
    if ($wslShells.Count -eq 0) {
        if (-not $Simulacro) { wsl.exe --shutdown *> $null }
        Write-Log 'Poca memoria: Docker Desktop y WSL cerrados'
        $script:actions += 'Docker y WSL cerrados'
    } else {
        Write-Log 'Poca memoria: Docker Desktop cerrado (WSL sigue: hay una terminal abierta)'
        $script:actions += 'Docker cerrado'
    }
}

function Get-TopProcesses {
    Get-Process | Group-Object Name | ForEach-Object {
        [pscustomobject]@{ name = $_.Name; gb = ($_.Group | Measure-Object PrivateMemorySize64 -Sum).Sum / 1GB }
    } | Sort-Object gb -Descending | Select-Object -First 5 |
        ForEach-Object { '- {0}: {1:N1} GB' -f $_.name, $_.gb }
}

function Send-Telegram([string]$text) {
    try {
        $cfg = @{}
        Get-Content $telegramEnv | Where-Object { $_ -match '^\s*[A-Z_]+=' } | ForEach-Object {
            $k, $v = $_ -split '=', 2; $cfg[$k.Trim()] = $v.Trim()
        }
        $url = "https://api.telegram.org/bot$($cfg['CLAUDIO_BOT_TOKEN'])/sendMessage"
        Invoke-RestMethod -Uri $url -Method Post -Body @{ chat_id = $cfg['CLAUDIO_CHAT_ID']; text = $text } | Out-Null
        return $true
    } catch {
        Write-Log "No se pudo avisar por Telegram: $($_.Exception.Message)"
        return $false
    }
}

# Avisa si toca (nivel 2 o más; uno cada 30 min salvo que el nivel suba)
function Send-AlertIfDue($state, [int]$level, [double]$freeGB, [int]$cpu, [bool]$cpuSustained) {
    if ($level -lt 2) { return $state.lastAlert }
    $last = $state.lastAlert
    $minutesSince = if ($last) { ((Get-Date) - [datetime]$last.time).TotalMinutes } else { [double]::MaxValue }
    if ($minutesSince -lt $NOTIFY_COOLDOWN_MINUTES -and $level -le [int]$last.level) { return $last }
    $lines = @("Claudio · PC con pocos recursos (nivel $level)",
        "Memoria comprometida libre: $freeGB GB · CPU: $cpu %")
    if ($cpuSustained) { $lines += "La CPU lleva más de $CPU_HIGH_MINUTES min por encima del $CPU_HIGH_PERCENT %." }
    if ($script:actions.Count) { $lines += "He hecho: $($script:actions -join '; ')." }
    if ($level -ge 3) { $lines += 'Lo que más gasta:'; $lines += Get-TopProcesses; $lines += 'Esto no lo cierro yo: decide tú.' }
    $prefix = if ($Simulacro) { '[Prueba] ' } else { '' }
    if (Send-Telegram ($prefix + ($lines -join "`n"))) { Write-Log "Aviso enviado por Telegram (nivel $level)" }
    return [pscustomobject]@{ time = (Get-Date).ToString('o'); level = $level }
}

function Get-LastAction($state) {
    # [Nau] 03/12/2026: el HUD de Rainmeter se desinstaló; solo se guarda la última acción en el estado.
    if ($script:actions.Count) { "$(Get-Date -Format 'HH:mm') $($script:actions -join ', ')" } else { $state.lastAction }
}

try {
    $script:actions = @()
    $state = Read-State
    Stop-OrphanMcp (Get-CimInstance Win32_Process)
    $freeGB = Get-FreeCommitGB
    $cpu = Get-CpuPercent
    $cpuStatus = Get-CpuStatus $state $cpu
    $level = if ($freeGB -lt $LEVEL3_GB -or $cpuStatus.sustained) { 3 }
             elseif ($freeGB -lt $LEVEL2_GB) { 2 }
             elseif ($freeGB -lt $LEVEL1_GB) { 1 } else { 0 }
    if ($level -ge 1) { Write-Log "Nivel ${level}: $freeGB GB de memoria comprometida libre, CPU $cpu %" }
    $escriba = Stop-IdleEscribaModel $state ($level -ge 1)
    if ($level -ge 2 -and $freeGB -lt $LEVEL2_GB) { Stop-DockerAndWsl }
    $lastAlert = Send-AlertIfDue $state $level $freeGB $cpu $cpuStatus.sustained
    $lastAction = Get-LastAction $state
    if ($Simulacro) { return }  # las pruebas no tocan el estado real
    [pscustomobject]@{
        escriba      = $escriba
        tempCleaned  = Clear-OldTemp $state
        cpuHighSince = $cpuStatus.since
        lastAlert    = $lastAlert
        lastAction   = $lastAction
    } | ConvertTo-Json | Set-Content $stateFile -Encoding utf8
} catch {
    Write-Log "Error: $($_.Exception.Message)"
}
