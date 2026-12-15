# Correr UMA vez na PROD:
#   powershell -ExecutionPolicy Bypass -File Instalar_envio_prod.ps1
# Cria a tarefa agendada "Enviar_base_dev": a cada 15 min corre Enviar_base_dev.py, que exporta a base 1x por dia
# (dia util, depois das 18:00) e a entrega a dev pelo Taildrop quando esta estiver online.
# Na dev importa-se quando se quiser: python Receber_base_prod.py. Log em C:\DataMarket\ENVIAR_BASE.txt
$ErrorActionPreference = 'Stop'
$pasta  = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $pasta 'Enviar_base_dev.py'
$python = (Get-Command python).Source
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'   # sem janela
if (Test-Path $pythonw) { $python = $pythonw }

$acao     = New-ScheduledTaskAction -Execute $python -Argument "`"$script`"" -WorkingDirectory $pasta
$gatilho  = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 15)
$config   = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
              -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName 'Enviar_base_dev' -Action $acao -Trigger $gatilho -Settings $config `
    -Principal $principal -Force | Out-Null
Write-Host "Tarefa Enviar_base_dev criada ($python, a cada 15 min; exporta 1x por dia depois das 18:00). Log: C:\DataMarket\ENVIAR_BASE.txt"
