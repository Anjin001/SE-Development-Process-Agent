# 本机执行器

打开桌面应用的「执行器设置」。程序会在本机查找命令，也可输入完整路径。模型标识留空时沿用本机配置。先用厂商自己的工具登录，工作台只保存路径、模型标识和所选执行器。设置按项目库保留，切换已有项目库时请核对页面显示的当前执行器。

选「保存设置」仅记录配置。选「设为默认」后重启生效。找不到原来的默认程序时仍可打开项目和历史，补回路径后再启动。工作台不会自行改用其他付费服务。

「测试连接」会向所选 CLI 发送一次请求。「执行完整自检」针对当前执行器，核对临时项目里的文件读写、实际命令和浏览器。自动发现程序、通过调用测试和通过工作区自检是三种不同状态。只有厂商明确报告用量时才记录实测 token，估算单列。

| 执行器 | 常用命令名 | 非交互接口和注意事项 |
| --- | --- | --- |
| CodeBuddy | `codebuddy`、`cbc`、`buddycn` | 中国版桌面入口沿用客户端所选模型。独立 CLI 可指定模型。 |
| Codex | `codex` | 使用 exec。Windows 使用原生可执行文件。 |
| [OpenCode](https://opencode.ai/docs/cli/commands) | `opencode` | run 输出 JSON 事件。通过 plan 和 build 区分查看与实现。模型可写成 provider/model。 |
| [TRAE Code CLI 2.0](https://docs.trae.cn/cli_command-line-parameters) | `traecli` | 使用 exec 的 JSON 事件和只读或工作区写入模式。请选择 CLI 入口，编辑器快捷方式无法接收这些参数。 |
| [Qwen Code](https://qwenlm.github.io/qwen-code-docs/en/users/features/headless/) | `qwen`、`qwen-code` | 使用非交互输入、流式 JSON 和自动编辑模式。 |
| [Claude Code](https://code.claude.com/docs/en/cli-reference) | `claude` | 使用 print 和流式 JSON。实现时开启编辑，审查时仅启用读取工具。 |
| [Gemini CLI](https://geminicli.com/docs/cli/cli-reference/) | `gemini` | 使用非交互模式、流式 JSON、只读规划或自动编辑。 |
| [GitHub Copilot CLI](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference) | `copilot` | 使用标准输入、JSONL 和文件工具。终端验证由工作台运行。 |

新适配器通过标准输入传递整段提示词，沿用原有项目预算、停止当前调用和恢复记录。不同 CLI 的本机权限、沙箱和插件能力不同，需在可信环境配置其项目权限。执行器没有直接终端或浏览器工具时，可提交命令和浏览器操作，由工作台在候选版本的独立副本中执行并保存证据。工作台自检只证明当次测试所覆盖的能力。

本仓库的 `tests/test_cli_adapters.py` 使用临时程序覆盖六种事件格式、参数、长提示词、文件回读、终端复验、重启、用量归属、错误和设置界面。它不会连接厂商，也无法证明某个未安装版本和账号可以实跑。真实接入时以本机实际自检和项目运行记录为准。
