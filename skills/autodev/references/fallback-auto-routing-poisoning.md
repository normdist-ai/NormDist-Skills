# Auto 路由被死凭证毒化 —— 诊断与修复

**症状**：客户端报 `AI_ProviderSpecificError: "All endpoints failed: None"`，或响应 13-31 秒。

**根因**：`fallback.yaml` 里 `credentials` 列表中某条凭证的 `api_key` 已失效（401），但其 `weight` 仍高，被 auto 路由当作首选。回退成功不代表链路健康。

## 决定性诊断（三步，必做）

**Step 1 — 直连链路里每个端点，看 HTTP 码：**

```bash
for c in $(python3 -c "import yaml; [print(c['name']+' '+c['base_url']) for c in yaml.safe_load(open('fallback.yaml'))['credentials']]"); do
  name=$(echo $c | cut -d' ' -f1); url=$(echo $c | cut -d' ' -f2)
  curl -s -o /tmp/$name.json -w "$name: HTTP %{http_code}\n" --max-time 10 "$url/v1/models"
done
```

**Step 2 — 对 401 的端点直接 chat 三连测，确认密钥死了（非临时）：**

```bash
for i in 1 2 3; do
  curl -s -o /tmp/f_$i.json -w "HTTP %{http_code} / %{time_total}s\n" --max-time 40 \
    -X POST "$base_url/v1/chat/completions" \
    -H 'Content-Type: application/json' -H "Authorization: Bearer ***" \
    -d '{"model":"auto","messages":[{"role":"user","content":"1"}],"max_tokens":5}'
done
# 3/3 HTTP 401 → 密钥死了，不是波动
```

**Step 3 — 对比 auto 延迟 vs 单模型直连延迟，量化回退成本：**

```bash
curl -s -o /dev/null -w "auto: %{time_total}s\n" --max-time 90 -X POST :3003/v1/chat/completions -d '{"model":"auto",...}'
curl -s -o /dev/null -w "直连: %{time_total}s\n" --max-time 60 -X POST :3003/v1/chat/completions -d '{"model":"<具体模型>",...}'
```

**判据**：直连 2 秒 / auto 13-31 秒 → auto 在为你死掉的端点买单。客户端超时阈值 < 13s 时报 "All endpoints failed"（其实最终成功了，只是超了客户端容忍）。

## 修复方案

**方案 A — 禁用死凭证**（推荐，1 行改动）：

```yaml
- name: freellmapi
  base_url: http://10.28.9.6:3001
  api_key: <dead-key>
  weight: 100
  enabled: false    # ← 加这行
```

改完 `deploy.py restart`，auto 直连真活供应商，延迟降到 2 秒级。

**方案 B — 换新 key**：如果该供应商是必要聚合入口，去对应端点拿新 key 填进 `api_key`。

## 关键陷阱

- 🔴 **HTTP 401 是确定性死**，不会自愈。`failover_cooldown_seconds: 60` 只冷却 60 秒就再试一次同一个死端点，白等。
- 🔴 **网关回退成功 ≠ 链路健康**：只要任一成员最终成功，网关就返回 200。日志里看不到失败。必须靠**延迟比对**判断，不能只看 HTTP 码。
- 🔴 **weight 决定试错顺序**：`weight: 100` 的死端点会让每次请求都先试一次再回退。这是延迟的主因。
- 🔴 **客户端 "All endpoints failed" 是误报**：客户端本地超时先触发，服务其实最终返回成功。诊断时先 `curl -w "HTTP %{http_code}"` 拿到服务端真实响应，再看错误文本。
- 🔴 **修改 fallback.yaml 属线上配置**：按铁律 14，修改前必须向张老师汇报方案与影响，禁止擅自改动。

## 案例（2026-08-29）

张老师报 auto 模型客户端 `AI_ProviderSpecificError: All endpoints failed`。诊断：
- auto 13-31s，直连 2.1s（差 6-15 倍）
- `.6:3001` (freellmapi, weight:100) 直接 chat 5/5 HTTP 401 Invalid API key
- 服务端 `.6:3001` 端口进程活着（docker-proxy），是**密钥失效不是服务挂了**

修复：按方案 A 禁用 freellmapi。修复后 auto 应回归 2 秒级。
