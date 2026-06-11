"""Constants for the trading agent."""

from datetime import time

# Market hours (Eastern Time)
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)

# Reasoning cycle interval in seconds
CYCLE_INTERVAL = 90

# Minimum buying power required for real trades (dollars)
BUYING_POWER_THRESHOLD = 100

# Maximum reasoning chain size in KB
MAX_REASONING_KB = 350
