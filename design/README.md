# design/

## 目录

```
tokens/design_tokens.json   唯一真源（颜色/字阶/圆角/动效/性能预算）
preview/                    PC 预览（生成中）
components/                 组件规格与截图（生成中）
```

## 规则

1. **所有视觉值必须来自 token**，代码里出现 `#3DDC97` 这种字面量就是 bug。
2. token 改动必须同时更新 `preview/`，并在 commit message 里写清影响范围。
3. 组件规格包含：默认态 / 悬停 / 按下 / 禁用 / 加载 五态。

## 生成链路（规划）

```
design_tokens.json
   ├─→ gen_qss.py     → Qt 样式表 + 常量头（C++）
   ├─→ gen_preview.py → preview/index.html（浏览器里点开就能看）
   └─→ gen_client.py  → 手机端主题（后续）
```

## 待补

- `preview/index.html`（毛玻璃在 Web 上是最容易做对的参考实现，用来定视觉）
- 组件五态截图
- 夜间/白天两套亮度适配