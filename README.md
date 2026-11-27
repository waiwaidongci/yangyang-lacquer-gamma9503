# 雕版补漆干燥工时估算

小型传统机器学习后端。带对数链接的 Gamma 回归及按日留出。提供台账校验与导入、参数校验与同步计算、结果复核和 CSV 导出。完整业务口径见 [BUSINESS.md](BUSINESS.md)。

## 本地运行

```sh
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19344/api/health
curl -fsS http://127.0.0.1:19344/api/spec
```

API 默认监听 `127.0.0.1:19344`。接口文档在 `/api/docs`，机器可读规范在 `/api/openapi.json`。数据保存在 SQLite 具名卷中，`docker compose down` 后仍可使用。服务首次启动会装载模拟业务数据。

| 本地演示账号 | 口令 | 权限 |
|---|---|---|
| `analyst@demo.local` | `Demo-2611!` | 导入数据、运行计算、核对结果 |
| `admin@demo.local` | `Demo-2611!` | 分析员权限及结果复核 |
| `viewer@demo.local` | `Demo-2611!` | 查阅来源、已批准的结果并导出 CSV |

## API 工作流

1. `POST /api/auth/login` 接收带 `email`、`password` 的 JSON。后续业务请求通过 `Authorization: Bearer <access_token>` 鉴权。
2. `GET /api/spec` 查看 CSV 列、参数和结果口径。`GET /api/datasets` 查找演示台账，或用 `POST /api/datasets` 提交带 `name`、`csv` 的 JSON。
3. `POST /api/runs` 提交 `dataset_id`、`label` 和可选的 `settings`。响应包含运行 ID 及最终状态。`GET /api/runs/{id}` 返回业务指标、表格或失败原因。
4. 负责人调用 `POST /api/runs/{id}/review`，提交 `decision`（`approved` 或 `rejected`）和 `note`。批准后可通过 `GET /api/runs/{id}/export/{table_key}` 下载业务表。表名和字段从运行结果取得。
5. 接件概率单使用 `POST /api/pickup-orders` 提交全组工单、开工/接件时刻、约定概率和同罐残差；`POST /api/pickup-orders/{id}/measurements` 补录实测并自动重判，`POST /api/pickup-orders/{id}/receive` 核对接件。签发依据见 `GET /api/pickup-orders/{id}/basis`，CSV 导出见 `GET /api/pickup-orders/export`；导出只包含未接件、未暂停且仍达门槛的单。

## 接件概率口径

领域入口为 `src/domain/pickup.py`。同一配漆罐的残差作为共享经验情景，检查该罐所有未干件是否能在接件时刻前完成；各罐成功概率相乘。已补录工单按实际干透时刻判定，并把新残差加入同罐样本后重估其余未干件。概率跌破门槛时未接件单转为 `paused`，重新达标自动恢复为 `issued`；已接件单保留原单快照，不再因后续补录改变状态。服务层用进程锁和最新数据库状态串行化签发、补录与接件竞争。

## 代码与配置

- `backend/src/domain` 实现数据规范、模拟样本和业务算法。
- `backend/src/services` 与 `backend/src/models` 实现台账、计算、用户权限和复核记录。
- `backend/src/routes`、`schemas` 和 `controllers` 提供 FastAPI 接口与输入输出约束。
- `backend/migrations` 和 `backend/scripts` 提供 SQLite 初始化和可重复执行的演示数据装载。

可在 `.env` 中配置 `BACKEND_PORT`、`SEED_DEMO` 和 `JWT_SECRET`。演示账号、默认签名密钥及模拟台账用于本地验证。启用演示数据也可执行 `docker compose exec -T backend python -m scripts.seed_demo`。
