# 项目规则：审查与成本纪律

你在本项目工作时必须遵守 ai-council 的审查纪律，完整版见 `docs/REVIEW_POLICY.md`，要点：

1. **成本纪律**：日常开发只做免费检查（跑通代码 + `evidence_scan` 工具扫描）；
   委员会 `council_audit` 默认用 `profile="daily"`（全 Flash 档）；
   **只有交付前终审才用 `profile="delivery"`**（成本约 30 倍）。
2. **目标选择**：改动集中在 backend → 审 `backend`；动了依赖或要交付 → 审整个项目根目录。
3. **审计后闭环**：读 `data/reports/audit-*.json` 的 `member_errors` / 红色维度 /
   `disagreements`，修复后先跑免费扫描复验，不得对未变的证据重复开委员会。
4. **证据纪律**：工具「未检出/跳过」不等于无风险；不得把子目录结论推广为项目级结论。
5. **禁止手搓**：引入功能优先复用成熟开源库；必须自研时在代码注释说明理由。
