# ============================================================================
# 备考 AI 笔记 · 端到端冒烟测试（Windows PowerShell）
#
# 用法：
#   # 1) 启动服务（另开一个窗口，mock 模式无需 API Key）
#   $env:EXAM_AI_MODE="mock"; python -m uvicorn backend.app.main:app --port 8000
#   # 2) 运行
#   powershell -ExecutionPolicy Bypass -File tools/smoke_test.ps1
#   可选：-Base http://127.0.0.1:8000 -KeepUser
# ============================================================================
param(
  [string]$Base = "http://127.0.0.1:8000",
  [switch]$KeepUser
)

$ErrorActionPreference = "Stop"
$script:failed = 0
$script:passed = 0

function Check([string]$name, [bool]$ok, [string]$extra = "") {
  if ($ok) {
    $script:passed++
    Write-Host "  PASS  $name" -ForegroundColor Green
  } else {
    $script:failed++
    Write-Host "  FAIL  $name  $extra" -ForegroundColor Red
  }
}

function Json($obj) { $obj | ConvertTo-Json -Depth 12 -Compress }

Write-Host "`n=== 健康检查 / 静态资源 ===" -ForegroundColor Cyan
$health = Invoke-RestMethod "$Base/api/health"
Check "health ok" ($health.status -eq "ok") (Json $health)
$ready = Invoke-RestMethod "$Base/api/ready"
Check "ready ok" ($ready.status -eq "ready")
$index = Invoke-WebRequest "$Base/" -UseBasicParsing
Check "首页可访问" ($index.StatusCode -eq 200 -and $index.Content -match "备考")
Check "首页引用 app.js" ($index.Content -match "app\.js\?v=")
foreach ($path in @("/static/app.js", "/static/math.js", "/static/style.css", "/manifest.json", "/static/icon-192.png", "/static/favicon.ico", "/terms", "/privacy", "/robots.txt")) {
  $r = Invoke-WebRequest "$Base$path" -UseBasicParsing
  Check "GET $path" ($r.StatusCode -eq 200)
}
$hdrs = (Invoke-WebRequest "$Base/api/health" -UseBasicParsing).Headers
Check "安全头 nosniff" ($hdrs["X-Content-Type-Options"] -eq "nosniff")
Check "安全头 CSP" ($hdrs["Content-Security-Policy"] -match "default-src")
Check "请求 ID" ([bool]$hdrs["X-Request-ID"])

Write-Host "`n=== 账号体系 ===" -ForegroundColor Cyan
$suffix = -join ((48..57) + (97..102) | Get-Random -Count 6 | ForEach-Object { [char]$_ })
$username = "smoke_$suffix"
$password = "smokePass88"
$publicCfg = Invoke-RestMethod "$Base/api/public/config"
Check "公开配置" ($publicCfg.version -ne $null)

$reg = Invoke-RestMethod "$Base/api/auth/register" -Method Post -ContentType "application/json" -Body (Json @{
  username = $username; password = $password; invite_code = ""
})
Check "注册成功" ([bool]$reg.token)
$auth = @{ Authorization = "Bearer $($reg.token)" }
$me = Invoke-RestMethod "$Base/api/auth/me" -Headers $auth
Check "当前用户" ($me.username -eq $username)
Check "管理员（首个用户）" ($me.is_admin -eq 1)

$badLogin = $null
try { Invoke-RestMethod "$Base/api/auth/login" -Method Post -ContentType "application/json" -Body (Json @{ username = $username; password = "wrongPass1" }) } catch { $badLogin = $_.Exception.Response.StatusCode.value__ }
Check "错误密码被拒" ($badLogin -eq 401) "status=$badLogin"

Write-Host "`n=== AI 录入（mock）===" -ForegroundColor Cyan
$ing = Invoke-RestMethod "$Base/api/ingest/text" -Method Post -Headers $auth -ContentType "application/json" -Body (Json @{ text = "求函数 f(x)=x^2 在 x=2 处的导数" })
Check "文本录入" ($ing.count -ge 1 -and $ing.questions.Count -ge 1)
$qid = $ing.questions[0].question_id
$again = Invoke-RestMethod "$Base/api/ingest/text" -Method Post -Headers $auth -ContentType "application/json" -Body (Json @{ text = "求函数 f(x)=x^2 在 x=2 处的导数" })
Check "去重缓存命中" ($again.source -eq "cache")

$q = Invoke-RestMethod "$Base/api/questions/$qid" -Headers $auth
Check "题目详情" ($q.id -eq $qid)
Check "自动生成复习卡" ($q.sr_cards.Count -ge 1)
$list = Invoke-RestMethod "$Base/api/questions?limit=10" -Headers $auth
Check "题目列表分页结构" ($list.total -ge 1 -and $list.items.Count -ge 1)
$cats = Invoke-RestMethod "$Base/api/categories" -Headers $auth
Check "分类树" ($cats.Count -ge 1)
$search = Invoke-RestMethod "$Base/api/search?q=%E5%AF%BC%E6%95%B0" -Headers $auth
Check "搜索接口" ($search.total -ge 0)

$confirm = Invoke-RestMethod "$Base/api/questions/$qid/confirm" -Method Post -Headers $auth
Check "确认入库" ($confirm.status -eq "confirmed")

Write-Host "`n=== 复习 ===" -ForegroundColor Cyan
$due = Invoke-RestMethod "$Base/api/review/due?limit=10" -Headers $auth
Check "待复习卡片" ($due.Count -ge 1)
if ($due.Count -ge 1) {
  $card = $due[0]
  $prev = Invoke-RestMethod "$Base/api/review/$($card.id)/preview" -Headers $auth
  Check "间隔预览" ((@($prev.intervals.PSObject.Properties).Count) -eq 6)
  $g = Invoke-RestMethod "$Base/api/review/$($card.id)/grade" -Method Post -Headers $auth -ContentType "application/json" -Body (Json @{ grade = 4 })
  Check "复习打分" ([bool]$g.next_due)
  $undo = Invoke-RestMethod "$Base/api/review/undo?card_id=$($card.id)" -Method Post -Headers $auth
  Check "撤销打分" ($undo.ok -eq $true)
}
$forecast = Invoke-RestMethod "$Base/api/review/forecast?days=7" -Headers $auth
Check "复习预测" ($null -ne $forecast.days)

Write-Host "`n=== 模考 ===" -ForegroundColor Cyan
$gen = Invoke-RestMethod "$Base/api/exam/generate" -Method Post -Headers $auth -ContentType "application/json" -Body (Json @{ n = 5; mode = "all"; time_limit_sec = 300 })
Check "组卷" ($gen.session_id -gt 0)
if ($gen.questions.Count -gt 0) {
  $answers = @{}
  foreach ($item in $gen.questions) { $answers["$($item.id)"] = "42" }
  $sub = Invoke-RestMethod "$Base/api/exam/submit" -Method Post -Headers $auth -ContentType "application/json" -Body (Json @{ session_id = $gen.session_id; answers = $answers; duration_sec = 30 })
  Check "交卷批改" ($null -ne $sub.score)
  $history = Invoke-RestMethod "$Base/api/exam/history" -Headers $auth
  Check "模考历史" ($history.Count -ge 1)
  $active = Invoke-RestMethod "$Base/api/exam/active" -Headers $auth
  Check "进行中会话查询" ($null -eq $active.session)
}

Write-Host "`n=== 诊断 / 图谱 ===" -ForegroundColor Cyan
$diag = Invoke-RestMethod "$Base/api/diagnosis" -Headers $auth
Check "诊断接口" ($null -ne $diag.predicted_score)
Check "诊断建议" ($diag.recommendations.Count -ge 0)
$graph = Invoke-RestMethod "$Base/api/graph" -Headers $auth
Check "图谱节点" ($graph.nodes.Count -ge 1)
$stats = Invoke-RestMethod "$Base/api/stats" -Headers $auth
Check "统计接口" ($null -ne $stats.questions)

Write-Host "`n=== 导出 ===" -ForegroundColor Cyan
foreach ($path in @("/api/me/export", "/api/me/export/markdown", "/api/me/export/anki", "/api/me/export/csv")) {
  $r = Invoke-WebRequest "$Base$path" -Headers $auth -UseBasicParsing
  Check "导出 $path" ($r.StatusCode -eq 200 -and $r.Headers["Content-Disposition"] -match "attachment")
}

Write-Host "`n=== 权限隔离 ===" -ForegroundColor Cyan
$other = Invoke-RestMethod "$Base/api/auth/register" -Method Post -ContentType "application/json" -Body (Json @{
  username = "smoke2_$suffix"; password = $password; invite_code = ""
})
$auth2 = @{ Authorization = "Bearer $($other.token)" }
$forbidden = $null
try { Invoke-RestMethod "$Base/api/questions/$qid" -Headers $auth2 } catch { $forbidden = $_.Exception.Response.StatusCode.value__ }
Check "跨用户访问被拒" ($forbidden -eq 404) "status=$forbidden"
$adminForbidden = $null
try { Invoke-RestMethod "$Base/api/admin/stats" -Headers $auth2 } catch { $adminForbidden = $_.Exception.Response.StatusCode.value__ }
Check "普通用户访问后台被拒" ($adminForbidden -eq 403) "status=$adminForbidden"
$adminStats = Invoke-RestMethod "$Base/api/admin/stats" -Headers $auth
Check "管理员统计" ($adminStats.users_total -ge 2)
$users = Invoke-RestMethod "$Base/api/admin/users" -Headers $auth
Check "用户列表" ($users.total -ge 2)

Write-Host "`n=== 注销清理 ===" -ForegroundColor Cyan
if (-not $KeepUser) {
  # 系统要求至少保留一个管理员：自删前先把另一个用户提升为管理员
  if ($me.is_admin -eq 1) {
    $allUsers = Invoke-RestMethod "$Base/api/admin/users" -Headers $auth
    $otherUser = $allUsers.items | Where-Object { $_.username -ne $username } | Select-Object -First 1
    if ($otherUser) {
      Invoke-RestMethod "$Base/api/admin/users/$($otherUser.id)" -Method Patch -Headers $auth -ContentType "application/json" -Body (Json @{ is_admin = 1 }) | Out-Null
    }
  }
  $del = Invoke-RestMethod "$Base/api/me" -Method Delete -Headers $auth -ContentType "application/json" -Body (Json @{ password = $password })
  Check "注销账号" ($del.ok -eq $true)
  $after = $null
  try { Invoke-RestMethod "$Base/api/auth/me" -Headers $auth } catch { $after = $_.Exception.Response.StatusCode.value__ }
  Check "注销后令牌失效" ($after -eq 401) "status=$after"
}

Write-Host "`n============================================" -ForegroundColor Cyan
Write-Host ("通过 {0} 项，失败 {1} 项" -f $script:passed, $script:failed) -ForegroundColor $(if ($script:failed -eq 0) { "Green" } else { "Red" })
if ($script:failed -gt 0) { exit 1 }
