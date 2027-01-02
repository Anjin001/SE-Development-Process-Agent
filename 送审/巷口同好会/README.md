# 巷口同好会

本机运行的兴趣社区。成员可以发布图文和视频，按兴趣发现同好，互相关注后私聊。演示账号与日常数据分开保存。

[送审导读与工作台导入](../README.md)　·　[本轮产品企划](./第04轮/product-brief.md)　·　[本轮技术规划](./第04轮/implementation-plan.md)　·　[交付清单与 SHA-256](./交付清单.json)

### 体验本地社区

1. 准备 Node.js 24.19.0 和 Edge 或 Chrome。解压 [第四轮源码](./第04轮/source.zip?raw=true) 或进入还原后的 `Project`，无需安装 npm 依赖。
2. 双击 `start-demo.bat`，按终端显示的本机地址打开演示环境。项目根目录的 README 列出了演示用账号。
3. 在两个独立浏览器会话中登录不同账号，浏览图文、视频，互相关注后进入消息页。也可以注册新账号。

`start.bat` 使用独立的日常数据库。演示数据和账号状态以当前打开的入口为准。

## 交付版本

| 轮次 | 原提交 | 源文件 | 需求与执行 | 交付源码 |
|---|---|---:|---|---|
| [第04轮](./第04轮/) | `e86095af` | 190 | [规格](./第04轮/specification.md) · [任务图](./第04轮/workflow.json) · [验收清单](./第04轮/release-5874bbc30c697e00.json) | [下载源码](./第04轮/source.zip?raw=true) |
| [第03轮](./第03轮/) | `7f73ac5f` | 187 | [规格](./第03轮/specification.md) · [任务图](./第03轮/workflow.json) · [验收清单](./第03轮/release-0ccf4a98efaf5038.json) | [下载源码](./第03轮/source.zip?raw=true) |
| [第02轮](./第02轮/) | `3827c892` | 161 | [规格](./第02轮/specification.md) · [任务图](./第02轮/workflow.json) · [验收清单](./第02轮/release-6ee4b36541ff0ea4.json) | [下载源码](./第02轮/source.zip?raw=true) |
| [第01轮](./第01轮/) | `f6459931` | 53 | [规格](./第01轮/specification.md) · [任务图](./第01轮/workflow.json) · [验收清单](./第01轮/release-ba3b50886a02f277.json) | [下载源码](./第01轮/source.zip?raw=true) |

每轮目录保留当轮源码、文档和交付附件。还原后的 `Project` 默认检出最后一轮，各轮的原始提交保存在本地 Git 的 `se-agent/releases/` 分支下。

[返回平台首页](https://github.com/Anjin001/SE-Development-Process-Agent#送审)
