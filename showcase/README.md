# AStockAgent · 作品展示页

> 一个私人证券研究台的静态展示：封面、六个工作区、四步决策走读。  
> 数据全部是示例家族虚构数据；不连接账户、不产生交易、不构成投资建议。

## 本地预览

```powershell
# 在仓库根目录
python -m http.server 8099 --bind 127.0.0.1 --directory showcase
```

打开 <http://127.0.0.1:8099/>。

> 直接双击 `index.html` 也能看，但 PWA / Service Worker 需要 http(s)。

## 结构

```text
showcase/
  index.html              封面 / 六幕 / 走读 / 关于 / 结束 / 灯箱
  styles.css              骨白、黑漆、黄铜；左目录 / 中截图 / 右页边
  app.js                  翻页、键盘、自动导览、走读、焦点管理
  sw.js                   PWA 离线缓存
  manifest.webmanifest    PWA manifest
  assets/
    shots/                六张 webp（真实 Advisor 页面截图）+ og-cover.jpg
    icons/                180 / 192 / 512 图标
    fonts/                可选本地字体（当前用系统字体栈）
```

## 交互

- **进入案卷**：封面 → 工作台导览
- **六幕**：今日 / 组合 / 研究 / 决策 / 记忆 / 报告
- **键盘**：`←` `→` 翻幕；`空格` 暂停/继续自动导览；`Esc` 关闭面板
- **决策走读**：问题 → 证据 → 三选项 → 备忘录
- **点击截图**：灯箱放大；“查看细节”按钮同样
- **关于 / 结束**：设计说明与边界说明
- **PWA**：支持安装到桌面；首次访问后离线可看

## 内容边界

- 示例家族是虚构的，不来自真实客户；
- 不展示真实账户、真实 API Key、真实交易；
- 不承诺收益；页面明确写“alpha 未证明”；
- 数据时点固定为 2026-12-04，避免把演示包装成实时建议。

## 线上地址

<https://b199510027373-create.github.io/AStockAgent/>

## 部署

静态站可部署到任意静态托管。当前已部署：

- GitHub Pages：`gh-pages` 分支根目录，仓库 Settings → Pages 已启用；

部署后把 URL 填进简历与产品文档；二维码可指向同一 URL。

## 截图来源

`assets/shots/*.webp` 来自 `docs/advisor-demo/*.png`，经 `cwebp` 压缩；  
原始 PNG 保留在 `docs/advisor-demo/` 便于打印/PDF。

## 与产品文档的关系

- 产品说明：[`docs/advisor_product_brief_v2.md`](../docs/advisor_product_brief_v2.md)
- 视觉锚点：[`docs/advisor_visual_anchors.md`](../docs/advisor_visual_anchors.md)
- 展示页是“可点开的作品”，不是产品本身；真实产品入口仍是本地 `app.py`。
