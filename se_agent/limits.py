"""Global input and model request limits."""

MAX_INPUT_BYTES = 1_000_000
MODEL_TIMEOUT_SECONDS = 600
# JSON escaping can expand an input byte to six bytes.
MAX_JSON_BODY_BYTES = 6 * MAX_INPUT_BYTES + 100_000
WORKER_LEASE_SECONDS = MODEL_TIMEOUT_SECONDS + 60

# 以下是退化保护：任何自动重试都必须有硬上限，否则一次持续失败的运行会
# 无限重试，既不产出结果也不会停下来，用户只能手动终止。
# 达到上限后一律转成「暂停 + 可操作说明」，不允许继续空转。
MAX_TASK_RETRIES = 30          # 同一任务被自动重新派发的最大次数
MAX_REPAIR_RETRIES = 8         # 同一任务被退回返工（复核/构建/验收）的最大次数
MAX_REPLAN_RETRIES = 3         # 同一轮流程自动重新编排的最大次数
MAX_ROUND_RETRIES = 60         # 单个运行内任务重试总次数的上限
# 外部命令必须有超时，否则 git 在锁文件/凭据提示上会永久挂住。
GIT_TIMEOUT_SECONDS = 60


def public_limits():
    return dict(max_input_bytes=MAX_INPUT_BYTES,
                model_timeout_seconds=MODEL_TIMEOUT_SECONDS)
