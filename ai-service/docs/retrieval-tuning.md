# 检索调优记录

本记录对应任务 4.1–4.7 的验证样例，相关自动化测试位于 `ai-service/tests/`。

## 切块（任务 4.1）

- 按 Markdown 标题层级切分，每块最多 600 字符，超长段落按句末标点切分。
- 每个片段携带 `页面标题 › 小节路径` 书签路径。
- 验证：
  ```bash
  cd ai-service && PYTHONPATH=. .venv/bin/pytest tests/test_chunker.py -q
  ```
- 覆盖：多级标题书签路径、长段落按句号切分、无标题纯文本页面。

## 中文与数字二元组分词（任务 4.2）

- 分词同时产出英文/数字词、单独数字、中文与数字二元组；切二元组前去掉中文与数字之间空白。
- 验证用例：查询 `第 1 天` 产生 `第1`、`1天`，命中包含 `第 1 天` 与 `第1天` 的文档。
- 验证：
  ```bash
  cd ai-service && PYTHONPATH=. .venv/bin/pytest tests/test_tokenizer.py tests/test_retriever.py::test_space_variant_chinese_query_hits -q
  ```

## 排序、去重与页级配额（任务 4.3）

- BM25 风格长度归一化：k1=1.5、b=0.75。
- 同页最多保留 3 个片段；相同 (page_id, section_path, text) 去重。
- 调优样例：短精准片段 `Milvus 向量数据库。` 排在长背景段落之前；两篇“第 1 天……”文档排在检索结果前二。
- 验证：
  ```bash
  cd ai-service && PYTHONPATH=. .venv/bin/pytest tests/test_retriever.py -q
  ```

## 平台原生搜索合并（任务 4.4）

- 本地片段排在前面，登录用户可合并平台原生搜索命中并排在本地片段之后，结果统一附带标题、小节路径与页面链接。
- 验证：`tests/test_retriever.py::test_native_search_merged_after_local`。

## 增量更新与健康状态（任务 4.5）

- 20 秒内重复刷新走 120 秒缓存；按内容哈希与 `updated_at` 判断页面是否变化；页面删除后从索引清理；写后可通过 `upsert_page` / `remove_page` 同步重建。
- 索引失败不阻塞健康检查，错误写入 `IndexHealth.last_error`，原有索引继续可用。
- 验证：
  ```bash
  cd ai-service && PYTHONPATH=. .venv/bin/pytest tests/test_index.py -q
  ```

## 权限感知过滤（任务 4.6）

- 检索接受当前用户可访问页面集合 `allowed_page_ids`，无权页面片段不返回；权限调整后下一次检索立即生效。
- 验证：`tests/test_retriever.py::test_permission_filter`。

## 2026-12-22 调优结果

```text
14 passed in 0.09s
```
