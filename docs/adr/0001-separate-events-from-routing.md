# 分离资讯事件身份与频道路由

同一来源可以经多个采集流报告同一条资讯事件。系统以“来源命名空间 + 原站稳定 ID/GUID”作为持久唯一边界，原站标识缺失时才使用规范化来源 URL；标题、时间和内容摘要不触发自动合并。一条事件只保留一个 cleaned 文件；频道关系只存入事件账本，不复制进 cleaned JSON，以避免内容重复并满足仓库外消费者严格的 13 键契约。

## Consequences

- `total_items` 统计唯一资讯事件，`channel_stats` 统计唯一事件与来源频道的关系，`stream_stats` 统计采集流观察次数。
- 进程重启后仍按持久事件身份去重；既有事件出现新频道命中时，只合并频道关系。
- 新采集流首次启用时只建立启动基线，不保存或计数当前快照。
- cleaned JSON 必须始终且恰好包含现有 13 个键；不得新增 `source_channels`、`observed_streams`、媒体字段或其他顶层键。第一期只覆盖本期触及的来源，Jin10 在分类研究解除 blocker 后再接入。
- 受影响 formatter、重复/修订路径和真实探针都必须断言输出键集合恰好等于这 13 个键：`cleaned_text`、`date`、`institution`、`title`、`period`、`category`、`researchers`、`content_type`、`source_json_path`、`content_digest`、`publish_time`、`source_url`、`article_id`。
- 严格 13 键适用于所有 cleaned 生产路径。现有 `CleanedConverter` 不再输出顶层 `tables`；表格继续以 Markdown 保留在 `cleaned_text`，结构化原值保留在 `source_json_path` 指向的原始 JSON。实现必须同步修正 converter 测试和相关格式文档，但不改写既有历史 cleaned 文件。
- 新账本可以只读既有 cleaned 文件来播种可确认的事件身份，但不修改、移动、重命名或补写历史文件，也不虚构历史文件中缺失的频道关系。
- 持久身份、频道关系和结构化来源媒体引用存入独立 SQLite 事件账本，不使用整体覆盖写的 JSON 状态文件，也不从输出文件名临时推断。
- 事件账本覆盖第一期触及的来源；监控统计只属于当前监控会话，重启时归零，账本中的事件身份不归零。
- 已确定的第一期采集流进入普通运行的默认配置；Jin10 分类 ticket 在解除 blocker 前不启用。
- 第一次启用前必须显式运行 bootstrap：只读既有 cleaned 文件并创建新账本。账本未初始化时，第一期采集流拒绝启动；普通监控启动不隐式扫描历史目录。
- 账本暂时不可写时只暂停受影响来源并报告 unhealthy，其他来源继续运行；不得绕过账本直接写文章文件。
- 启动时检查 SQLite 完整性。账本损坏时保留原文件并失败关闭，使用只读历史文件重建和校验新账本后再替换，不得静默清空。
- 沿用来源现有轮询节奏：WSCN 30 秒，Qihuo 和 FX678 60 秒，Sina、WSJ 和 OilPrice 300 秒。
- `stream_stats` 在 adapter 入口、事件去重之前计数，不统计空轮询或 HTTP 请求次数。
- `event_channels` 保存去重、排序后的原站稳定频道或 feed 标识；中文显示名由映射层提供，不进入 cleaned JSON。
- Qihuo 32 等图文来源的媒体类型、公开 URL 和 remark 存入账本的 `event_media`；可读的 remark 和公开 URL 使用现有 `cleaned_text` 表达，不下载图片、不做 OCR。
- 公开正文、摘要、remark 或结构化媒体至少有一种有效内容时才保存；VIP、锁定、仅标题和完全空内容跳过并进入跳过统计。
- 原站 ID/GUID 和规范化来源 URL 都缺失时跳过并进入无效身份统计，不使用标题、发布时间或内容摘要制造事件身份。
- 上线前的历史文件保持不变。新契约创建的事件文件仅在 13 键内容发生修订时原路径原子更新，不新增事件文件，也不增加 `total_items`；频道或媒体关系变化只更新账本，新增频道关系只增加相应 `channel_stats`。
