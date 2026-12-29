# 豹子头 logo 规格书（给"自己出图"用）

## 1. 用在哪

| 位置 | 显示尺寸 | 文件 |
|---|---|---|
| 1.0 设置页侧栏顶部 | 84×84 | `openpilot/selfdrive/assets/images/epl_mark.png`（原图 ≥512） |
| 设计稿侧栏 | 26×26 | `design/logo/mark-128.png` |
| 源文件 | 矢量 | `design/logo/epl-mark.svg` |

结论：**必须在小到 26×26 时还能一眼认出是豹子头**。

## 2. 硬性要求

- 1:1 正方形；矢量源（SVG）+ 512×512 PNG 各一份
- 扁平几何（flat geometric）**不要**写实、3D、毛发细节、投影、复杂渐变
- 不要文字、不要水印
- 主体是单色剪影，靠**轮廓**就能读，不靠细节

## 3. 配色（design tokens）

| 用途 | 色值 |
|---|---|
| 徽章底 | `#0C1116`（深色底上用 `#0B0D10`） |
| 描边渐变 | `#4DA3FF` → `#3DDC97`（info → success） |
| 豹头毛色 | `#F2F4F7`（顶部）→ `#D6DEE8`（底部） |
| 眼/鼻/斑点 | `#0C1116`（镂空感） |
| 可选点缀 | `#8B7CFF`（nav 紫） |

## 4. 构图

- 构图居中，四周留 ≥ 8% 内边距
- 圆角方形底：圆角 ≈ 宽度 × 0.25（64 网格里是 rx 16）
- 描边宽度 ≈ 宽度 × 0.04（64 网格里是 2.5）
- 豹头占画面约 70%
- 对称正面（或 3/4 侧脸也行，但正面最稳）

## 5. 形象要点（"豹子头 | 零充"）

豹子 vs 猫/熊的分界：

- **耳**：短三角圆耳，略向外张（别做长竖耳 → 兔；别做正圆耳 → 熊）
- **眼**：杏仁形或锐利三角眼，**带高光**（小尺寸才有神）
- **鼻**：宽倒三角，占脸部中线
- **斑点**：额头 3 点 + 脸颊 2 点（豹纹；小尺寸可省）
- **脸型**：宽颧骨、略收下巴，不要太圆
- 可选：额头纹、胡须点、口吻部

## 6. 交付与替换

1. 把 SVG 存为 `design/logo/epl-mark.svg`
2. 导出 512 PNG：`python design/logo/export.py --size 512`
   （无 playwright 时手动导出 512 PNG 放到 `design/logo/mark-512.png`）
3. 拷贝到应用：`openpilot-1.0/openpilot/selfdrive/assets/images/epl_mark.png`
4. 验证：`python tools/check_all.py --tree <1.0 树>` 期望 11/11
5. 设计稿引用的是 `design/logo/mark-128.png`（同步换掉）

## 7. AI 绘图提示词（可直接复制）

**英文（推荐，出图模型更吃）**

```
flat vector logo mark, front-facing leopard head, geometric minimal style,
short rounded triangular ears, almond eyes with white highlight,
wide inverted-triangle nose, small round leopard spots on forehead and cheeks,
white silhouette (#F2F4F7) on a dark rounded-square badge (#0C1116)
with a blue-to-green gradient outline (#4DA3FF to #3DDC97),
centered, generous padding, no text, no 3D, no fur detail,
high contrast, readable at 24px, square 1:1, 512x512
```

**负面词**

```
photorealistic, 3d render, fur strands, text, letters, watermark,
long rabbit ears, round bear ears, smiling, busy detail, drop shadow, blur
```

## 8. 出图后自检

- [ ] 缩到 26×26 还能认出是猫科动物
- [ ] 遮住颜色（转纯黑白）轮廓依然清晰
- [ ] 耳朵不尖长（兔）、不纯圆（熊）
- [ ] 眼睛有高光/瞳孔，不是一条线
- [ ] 底色是深色，logo 能直接叠在 `#0B0D10` 上不脏
