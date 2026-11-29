# 海洋环境监测数据分析系统

海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/current_window.py  海流时段取样与模型验证窗口接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/current_window.py  时段取样回执与验证窗口领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 站点登记 | `station_register` | 监测站点 | 站点编号、站点名称、所属海域 |
| 水质监测 | `water_quality` | 水质数据 | 监测站点、水温读数、盐度读数 |
| 浮游生物调查 | `plankton_survey` | 浮游生物记录 | 调查站点、网具型号、采样深度 |
| 底栖生物调查 | `benthos_survey` | 底栖生物记录 | 调查站点、底质类型、采样工具 |
| 沉积物分析 | `sediment_analysis` | 沉积物样品 | 采样站点、采样深度、粒度组成 |
| 营养盐监测 | `nutrient_monitor` | 营养盐数据 | 监测站点、硝酸盐浓度、磷酸盐浓度 |
| 赤潮预警 | `red_tide_alert` | 赤潮记录 | 发生海域、优势藻种、藻密度 |
| 海气观测 | `meteorological_obs` | 气象数据 | 观测站点、风速读数、风向数据 |
| 海流测量 | `current_measure` | 海流数据 | 测量站点、流速数据、流向数据 |
| 生物多样性评估 | `biodiversity_index` | 评估记录 | 评估区域、Shannon指数、Simpson指数 |
| 污染源排查 | `pollution_source` | 排查记录 | 排查区域、污染类型、疑似来源 |
| 栖息地制图 | `habitat_map` | 栖息地图层 | 图层名称、覆盖海域、底质类型 |
| 设备部署 | `equipment_deploy` | 设备记录 | 设备编号、设备类型、部署站点 |
| 数据校准 | `data_calibration` | 校准记录 | 仪器编号、校准项目、标准值 |
| 调查航次 | `research_voyage` | 航次档案 | 航次编号、调查海域、起止日期 |
| 模型模拟 | `model_simulation` | 模拟记录 | 模拟主题、模型类型、输入参数 |
| 评价报告 | `assessment_report` | 报告档案 | 报告标题、监测周期、评价海域 |
| 协作单位 | `cooperation_unit` | 协作档案 | 单位名称、协作内容、协作周期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`，用于承载各模块业务逻辑。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 海流时段取样回执与模型验证窗口

模型员在测量页选夜班跨日窗口时，凭**时段取样回执**把实际选中的观测用于模型验证：

- `GET /api/current_measure/window?station=&start=&end=&size=&cursor=`
  时段窗口取样。窗口**含起点不含终点** `[start, end)`，按测量时刻排序，
  同秒读数用测量身份（id）区分；翻页使用 `(测量时刻, id)` **键集游标**，
  迟到补报不会顶掉午夜等边界记录。响应携带 `receipt`（时段取样回执）与
  `rejected`（窗口内被排除的记录及原因）。只有**同海区同站号的已校验**数据
  进入合法观测集合，邻站同名点会被拒绝并说明原因；每条的流速流向取自同一读数。
- `GET /api/current_measure/receipts/{receipt_id}`
  重新打开验证页面时凭回执关联测量详情，返回实际采用的测量条目和速向，
  并用 `decision` 说明**可继续验证**或**需重查窗口**（窗口内合法观测集合
  因迟到/补录数据变化时，旧回执判定为需重查）。
- `POST /api/model_simulation/{entry_id}/validate`
  凭回执提交模型验证（`{receipt_id, selected_ids?}`，缺省采用回执内全部合法观测）。
  集合已变化时**暂扣验证响应**并提示重查；手选记录仍待核验、属邻站同名点或
  不在窗口内时**拒绝计算**并逐条给出原因；全部合法则确认窗口并把模拟记录置为已验证。
- `GET /api/model_simulation/{entry_id}/validation-window`
  回查**已确认验证窗口**：完整列出本次纳入的合法观测身份及其原始时刻，
  快照在验证通过时冻结，不受后补数据影响。

回执按窗口内容寻址：同一时间范围出现两份观测集合时，新旧回执各自独立，
旧回执的验证请求会被暂扣，需重新取样后再提交。
