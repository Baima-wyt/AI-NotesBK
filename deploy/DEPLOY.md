# Linux 服务器部署指南（8G 内存机）

## 一、资源占用评估（8G 完全够用）
| 组件 | 内存 |
|---|---|
| uvicorn ×2 worker | ~200-300MB |
| Nginx | ~20MB |
| 本地 OCR（RapidOCR，懒加载） | ~200MB（仅在录题时使用） |
| SQLite | 忽略（文件库） |
| AI 识别 | 云端 API，本机零占用 |
**合计 < 800MB**，单机可支撑数千注册用户。

## 降本引擎（已内置）
1. **去重缓存**：同一张图/同一段文字只调一次 AI，重复上传 0 成本复用；
2. **本地 OCR 预筛**：RapidOCR 本地提取文字，纯文字题只调便宜文本模型（约视觉模型 1/10 成本）；
   低置信度/含公式自动升级视觉大模型，质量有兜底。
   - 开关：`EXAM_LOCAL_OCR=auto|off`；置信度阈值：`EXAM_LOCAL_OCR_MIN_CONF=0.85`
   - 效果在管理页"今日成本构成"可见（缓存/本地OCR/视觉模型 三类计数）。
   - 前置系统库（缺了会 import 失败并**静默降级**为视觉模型）：
     `sudo apt install -y libgl1 libglib2.0-0`
   - wheel 可用性：`onnxruntime` 对 Python 版本/架构敏感，**Python 3.13 或 ARM64**
     可能没有 wheel。装不上时直接 `EXAM_LOCAL_OCR=off`（功能不受影响，只是成本上升）。
     装完自检：`python -c "import rapidocr_onnxruntime"`。

## 二、快速部署
```bash
git clone <你的仓库> /opt/examnotes && cd /opt/examnotes
sudo -E APP_DIR=/opt/examnotes DOMAIN=你的域名 bash deploy/setup.sh
# 编辑 /opt/examnotes/.env 填入 EXAM_API_KEY，然后：
sudo systemctl restart examnotes
```
> `APP_DIR` 可以换成任意绝对路径（如 `/home/bmahe/examnotes`），setup.sh 会把它
> 填入 systemd 单元的 `@APP_DIR@` 占位符，不存在硬编码目录。

## 三、手动步骤（等价于 setup.sh）
1. `python3 -m venv venv && venv/bin/pip install -r backend/requirements.txt`
2. 建 `$APP_DIR/.env`（参考 `.env.example`）。⚠️ `EXAM_DATA_DIR` 若写相对路径，
   是相对**项目根**解析（不是当前工作目录），生产建议直接写绝对路径；`chmod 600 .env`
3. 装 systemd 单元（**不要直接 cp**，否则 `@APP_DIR@` 会原样留在文件里）：
   ```bash
   APP_DIR=/opt/examnotes
   sed -e "s#@APP_DIR@#$APP_DIR#g" deploy/examnotes.service \
       | sudo tee /etc/systemd/system/examnotes.service >/dev/null
   sudo systemctl daemon-reload && sudo systemctl enable --now examnotes
   ```
4. `sudo cp deploy/nginx.conf /etc/nginx/sites-available/examnotes`（改域名）→ 建软链 → `nginx -t && systemctl reload nginx`
5. HTTPS：`sudo certbot --nginx -d 你的域名`
6. 备份：`deploy/backup.sh` 放入 `/etc/cron.daily/`

## 四、商业化运营配置
| 环境变量 | 说明 |
|---|---|
| `EXAM_INVITE_CODE` | 设置后注册需邀请码（控制用户增长/售卖邀请码）；留空=开放注册 |
| `EXAM_DAILY_LIMIT` | 每用户每日 AI 录入上限（默认 100），核心成本闸门 |
| `EXAM_MAX_UPLOAD_MB` | 单图上限（默认 8MB） |
| `EXAM_SECRET_KEY` | 令牌签名密钥（多实例/换机时必须固定，否则用户掉线） |

## 五、运维要点
- **日志**：`journalctl -u examnotes -f`
- **重启**：`sudo systemctl restart examnotes`
- **备份恢复**：解压 `uploads-*.tar.gz` + 覆盖 `db-*.db`（先停服务）
- **升级代码**：`git pull && sudo systemctl restart examnotes`（SQLite 自动迁移旧表）
- **微信内访问**：把 `https://你的域名` 发到微信，点开即可（H5，无需安装 App）

## 六、安全清单（上线前自查）
- [ ] `.env` 权限 600，且已加入 `.gitignore`（不入库）
- [ ] HTTPS 已启用（certbot 自动续期）
- [ ] `EXAM_INVITE_CODE` 或自建支付/发码流程，避免 AI 费用被白嫖
- [ ] `EXAM_DAILY_LIMIT` 按你的模型预算设定
- [ ] 每日备份 cron 已生效（检查 `backups/` 目录）
