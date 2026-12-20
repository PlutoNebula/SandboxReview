def validate_spec(spec: object) -> dict:
    if not isinstance(spec, dict) or any(not isinstance(spec.get(field), str) for field in ("name", "description")):
        raise ValueError("功能描述需要提供 name、description 和 checkpoints。")
    checkpoints = spec.get("checkpoints")
    if not isinstance(checkpoints, list) or not checkpoints:
        raise ValueError("功能描述需要至少一个验收点。")
    ids = set()
    for checkpoint in checkpoints:
        if (not isinstance(checkpoint, dict) or not isinstance(checkpoint.get("id"), str)
                or not isinstance(checkpoint.get("goal"), str) or checkpoint["id"] in ids):
            raise ValueError("每个验收点需要独立的 id 和目标。")
        ids.add(checkpoint["id"])
        conditions = checkpoint.get("expect")
        if not isinstance(conditions, list) or not conditions:
            raise ValueError(f"验收点 {checkpoint['id']} 需要页面断言。")
        for condition in conditions:
            if (not isinstance(condition, dict) or not isinstance(condition.get("selector"), str)
                    or set(condition) not in ({"selector", "text"}, {"selector", "contains"})
                    or not all(isinstance(value, str) for value in condition.values())):
                raise ValueError(f"验收点 {checkpoint['id']} 的断言需要 selector 和 text 或 contains。")
    return spec
