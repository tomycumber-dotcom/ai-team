def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
 if value < low:
 return low
 if value > high:
 return high
 return value
