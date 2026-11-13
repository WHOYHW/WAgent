# O1 真机冒烟（文档 20 AC-20c 流量侧）：后端 /metrics 可达 + Prometheus targets UP + 样本进库。
# 前置：
#   1) backend/.env 写 METRICS_ENABLED=true，宿主机 uvicorn 起在 8000（uvicorn app.main:app --port 8000）
#   2) docker compose up -d prometheus（或全栈）
#   3) 打一轮流量（eval.run_eval --live 或手动对话）后跑本脚本
# PowerShell 5 兼容：无 Invoke-WebRequest -SkipHttpErrorCheck，非 2xx 断言走 try/catch。
# 本文件含中文注释，必须存 UTF-8 with BOM（否则 PowerShell 5 按 ANSI 读取会静默吞掉后续赋值行）。
$ErrorActionPreference = "Stop"

function Get-Http([string]$Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 10
        return @{ Status = [int]$r.StatusCode; Body = $r.Content }
    } catch {
        $code = 0
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        return @{ Status = $code; Body = "" }
    }
}

$fail = $false

# 1) 后端 /metrics 直连：200 且含 wagent_* 指标名
$m = Get-Http "http://localhost:8000/metrics"
if ($m.Status -eq 200 -and $m.Body -match "wagent_chat_turns_total") {
    Write-Host "[OK] /metrics 200，wagent_* 指标暴露正常"
} else {
    Write-Host "[FAIL] /metrics status=$($m.Status)（后端未起或 METRICS_ENABLED=false）"
    $fail = $true
}

# 2) Prometheus targets：wagent job UP
$t = Get-Http "http://localhost:9090/api/v1/targets"
if ($t.Status -ne 200) {
    Write-Host "[FAIL] Prometheus 不可达（docker compose up -d prometheus）"
    $fail = $true
} else {
    $wagent = ($t.Body | ConvertFrom-Json).data.activeTargets |
        Where-Object { $_.labels.job -eq "wagent" }
    if ($wagent -and $wagent.health -eq "up") {
        Write-Host "[OK] Prometheus target wagent UP"
    } else {
        Write-Host "[FAIL] wagent target DOWN（检查 METRICS_ENABLED 与 host.docker.internal）"
        $fail = $true
    }
}

# 3) 样本进库：任一 wagent_ 指标可查询
$q = Get-Http "http://localhost:9090/api/v1/query?query=wagent_http_requests_total"
if ($q.Status -eq 200 -and $q.Body -match "wagent_http_requests_total") {
    Write-Host "[OK] wagent_http_requests_total 样本已在 Prometheus 进库"
} else {
    Write-Host "[WARN] 暂无样本（刚起栈需等一个 scrape_interval=15s，或尚未打流量）"
}

if ($fail) { exit 1 }
Write-Host "SMOKE PASS"
