# Minimal Windows probe — PowerShell read-only
Write-Host "PROBE_HOST=$env:COMPUTERNAME"
try { $cs = Get-CimInstance Win32_ComputerSystem; Write-Host "MEM_TOTAL_GB=$([math]::Round($cs.TotalPhysicalMemory/1GB))" } catch {}
try { $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1; Write-Host "CPU_MODEL=$($cpu.Name)" } catch {}
try { $d = Get-PSDrive C | Select-Object -First 1; $pct = if ($d.Used -and $d.Free) { [math]::Round($d.Used/($d.Used+$d.Free)*100) } else { 0 }; Write-Host "DISK_USED_PCT=$pct" } catch {}
try { nvidia-smi --query-gpu=utilization.gpu,temperature.gpu --format=csv,noheader,nounits 2>$null | ForEach-Object { Write-Host "GPU_$_" } } catch {}
Write-Host "PROBE_DONE=1"
