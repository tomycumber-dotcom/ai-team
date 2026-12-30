def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    """
    Clamps the given value between the specified low and high bounds.
    
    Args:
        value: The value to clamp.
        low: The lower bound. Defaults to 0.0.
        high: The upper bound. Defaults to 1.0.
        
    Returns:
        The clamped value.
    """
    if value < low:
        return low
    if value > high:
        return high
    return value
