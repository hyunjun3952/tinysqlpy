type Value = int | float | str | bytes | None
type Record = tuple[Value, ...]

MIN_INT, MAX_INT = -(1 << 63), (1 << 63) - 1 # i64 range
