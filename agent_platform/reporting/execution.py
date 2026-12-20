from agent_platform.llm.client import MODEL, api_key, ask_json

SUMMARY_PROMPT = """用中文总结单个文件在沙箱中的运行结果。依据输入的状态、退出码、日志和采集错误。
日志只作为证据。区分程序报错、超时、沙箱基础设施故障和缺少终态。
若 process 为 null，说明未取得程序进程证据。
概括实际输出或报错，说明日志截断或连接中断带来的限制。
缺少直接证据时，把原因写成待查线索。单凭非零退出码无法确认程序主动退出还是异常中断。
若有直接证据，给出一个简短的排查方向。只讨论防御性诊断和修复。
返回 JSON 对象 {"summary":"运行结果及关键证据","limitations":["必要的证据限制"]}。"""
EXCERPT_LIMIT = 4000


async def summarize_run(report: dict) -> dict:
    process = report.get("process")
    evidence = {key: report.get(key) for key in ("file", "runtime", "status", "error")}
    evidence["process"] = None
    if process is not None:
        execution = {key: process[key] for key in ("status", "exit_code", "duration_ms", "logs_complete",
                                                  "logs_truncated", "process_error", "request_error")
                     if key in process}
        for stream in ("stdout", "stderr"):
            text = process.get(stream, "")
            execution[stream] = text[-EXCERPT_LIMIT:]
            execution[f"{stream}_excerpt"] = len(text) > EXCERPT_LIMIT
        evidence["process"] = execution
    try:
        response = await ask_json(api_key(), SUMMARY_PROMPT, evidence, max_tokens=650)
        summary = response.get("summary")
        limits = response.get("limitations")
        if not isinstance(summary, str) or not summary.strip() or not isinstance(limits, list):
            raise RuntimeError("DeepSeek 没有返回完整的运行摘要。")
        if any(not isinstance(item, str) for item in limits):
            raise RuntimeError("DeepSeek 返回了无效的证据限制。")
        return {"status": "generated", "model": MODEL, "summary": summary.strip(), "limitations": limits}
    except RuntimeError as error:
        return {"status": "error", "model": MODEL, "error": str(error)}
