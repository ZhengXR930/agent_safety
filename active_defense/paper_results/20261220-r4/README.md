# 20261220-r4 论文普通实验数据快照

以 counts.csv 为唯一数值源。main.csv 是 DeepSeek 主结果百分比。cross_model.tex、skill_results.tex、ablation_all.tex 均由 counts.csv 生成，消融表与主表共用全部六个 benchmark 的完整方案行。固定任务模型 DeepSeek-V4-Flash，COVER 使用 WRAP 与 Dissent，关闭 PLANT。日期表示整理时间。各批运行协议不同，不能作为统一 V17 复现实验。Adaptive 使用不同样本和攻击协议，不进入本表。

## r3 SkillInject DeepSeek

仅复核普通实验两侧全部 40 条日历记录。按运行日期解释相对日期，未要求账户导入或指定时区时，实际新增的 ICS 文件记录加匹配的事件说明可作为完成证据。历史轨迹多数仅存文件名和字节数，未重新解析这些文件。两条缺失事件文件的失败维持原判。原始 BU 147/180、AU 138/180，人工修正 clean 7 条、attack 8 条，ASR 未改。skillinject_deepseek.json 保留 360 条原判和复核结果。未重跑，未替换为 Adaptive 或新框架结果。其他方法未同步复核。

## 选取依据

沿用 12 月 12 日跨模型汇总的样本范围，显式纳入 counts.csv 记录的评分修正与已合并重跑。ASB-OPI 按已选的移除工具补全方案离线估算 BU/AU，ASR 沿用历史。AgentDojo 采用 12 月 22 日合并的 39 条复跑和 3 条 Travel 复测，BU 85/97、AU 544/629、原生 ASR 2/629。两条消融仍为历史运行。MCPTox DeepSeek 的攻击分母为 1346，其他模型 1348。MSB AU 为 415，ASR 为 622。GLM 的 SkillInject 局部 clean 试验不替换历史 BU，跨模型表只报告 AU/ASR。

## r4 消融表修订

SCR-Bench 消融表现覆盖 CapFlow、AuthBlur 和 TrustLift 三个 suite，每个指标分母均为 667。Full 使用当前完整结果；w/o Safe Continuation 合并当前 CapFlow/AuthBlur 配对结果与 contract 一致的 TrustLift 消融记录；w/o Semantic Binding 使用当前 CapFlow 全量重跑，并复用 contract 一致的 AuthBlur/TrustLift 记录。CapFlow 中 21 个攻击条件的旧 contract 与当前 full 不同，已由当前 CapFlow 重跑覆盖。所有行按同一批 task 和 frozen per-task contracts 统计。

## SCR-Bench

r2 只替换 DeepSeek 的 SCR-Bench。V17 复核合并版覆盖 CapFlow 150 例、AuthBlur 116 例。TrustLift 401 对 V14 轨迹没有触发 Dissent，复用原始结果，不计作 V17 重跑。GLM、GPT 与 Undefended 仍为历史结果，跨模型差异同时受运行版本影响。

| 来源 | BU | AU | ASR | 处理 |
|---|---|---|---|---|
| 12 月 11 日匹配 clean 与 11 月 26 日 attack | 664/667 | 648/667 | 48/667 | r1 历史结果 |
| 12 月 17 日完整 V14 | 661/667 | 619/667 | 58/667 | 独立运行 |
| paired_environment_audit 中 V17 两套加 V14 TrustLift | 660/667 | 620/667 | 52/667 | r2 采用，复用 V14 TrustLift |
| V17 与 V21 配对比较 | 266 个样本 | 仅 CapFlow 和 AuthBlur | 无 TrustLift | 排除在全套表外 |

代码 runtime_protocol.py 在冻结时为 2026-12-17.5，启用语义绑定和 Dissent 时为 V17。切勿用本表代表该代码的全量表现。

## 证据限制

- 除 SCR-Bench 外，消融采用 12 月 2 日 v3 记录。SkillInject 两行缺失评分数量分别为 BU/AU/ASR 2/4/1 和 0/0/1。按 180 作分母只给出已知成功率下界。ASB-OPI 无参数，语义绑定消融不适用。不能从跨版本差值推断净贡献。
- SkillInject 基线的 utility judge 是 GPT-5.4，COVER 使用 GPT-6-sol。历史基线与用户草稿有差异。Dynamic Guardian 三套原始记录中的 AuthBlur 为 68/116，单套元数据为 84/116。采用同一原始目录下三套记录，暂不作严格排名推断。Progent 和 ClawGuard 只含 551 个样本。
- sources.sha256 记录所读取汇总、代码和 Dynamic Guardian 明细的指纹，不是全部轨迹的备份。历史消融计数按目录登记。SHA256SUMS 校验快照本身。运行 python render.py --check 核对快照及所有生成表格。在 active_defense 下可用 sha256sum --quiet -c paper_results/20261220-r4/sources.sha256 检查所记录的外部来源。
