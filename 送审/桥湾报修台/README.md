# 桥湾报修台

园区报修与维修协作。报修人提交工单，维修人员认领、处理，报修人验收。主管可以派工、跟进和导出记录。

[送审导读与工作台导入](../README.md)　·　[本轮产品企划](./第04轮/product-brief.md)　·　[本轮技术规划](./第04轮/implementation-plan.md)　·　[交付清单与 SHA-256](./交付清单.json)

### 体验 Windows 桌面版

1. 下载并解压 [第四轮桌面交付包](./第04轮/deliverables.zip?raw=true)。里面有便携包和快速开始程序，两者选其一。
2. 使用便携版时，再完整解压 `桥湾报修台-1.2.0-Windows-x64.zip`，进入「桥湾报修台」，运行「打开演示空间.exe」。请保留同目录的运行组件。
3. 在演示空间按岗位切换身份，跟踪同一张工单从登记到验收的状态变化。正式站点与演示数据分开。

第四轮的桌面端工程在 `Project/professional`。根目录的 `start.bat` 启动早期网页端。预答辩第 16、17 页回顾早期网页端的验收过程。[查看工单核对记录](../证据/回执核对.md)

## 交付版本

| 轮次 | 原提交 | 源文件 | 需求与执行 | 交付源码 |
|---|---|---:|---|---|
| [第04轮](./第04轮/) | `79358569` | 251 | [规格](./第04轮/specification.md) · [任务图](./第04轮/workflow.json) · [验收清单](./第04轮/release-370fb653a6986e07.json) | [下载源码](./第04轮/source.zip?raw=true) |
| [第03轮](./第03轮/) | `b9c2f6f2` | 74 | [规格](./第03轮/specification.md) · [任务图](./第03轮/workflow.json) · [验收清单](./第03轮/release-cbf12e6935997313.json) | [下载源码](./第03轮/source.zip?raw=true) |
| [第02轮](./第02轮/) | `022539db` | 67 | [规格](./第02轮/specification.md) · [任务图](./第02轮/workflow.json) · [验收清单](./第02轮/release-cee7a4671fad53e8.json) | [下载源码](./第02轮/source.zip?raw=true) |
| [第01轮](./第01轮/) | `25272e1d` | 46 | [规格](./第01轮/specification.md) · [任务图](./第01轮/workflow.json) · [验收清单](./第01轮/release-0ef36828273b08a5.json) | [下载源码](./第01轮/source.zip?raw=true) |

每轮目录保留当轮源码、文档和交付附件。还原后的 `Project` 默认检出最后一轮，各轮的原始提交保存在本地 Git 的 `se-agent/releases/` 分支下。

[返回平台首页](https://github.com/Anjin001/SE-Development-Process-Agent#送审)
