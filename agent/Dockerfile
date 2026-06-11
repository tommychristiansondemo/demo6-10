# Agent Dockerfile - LangChain trading agent container
FROM python:3.11-slim AS base

# Prevent Python from buffering stdout/stderr
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Default environment variables for AWS and application config
ENV AWS_DEFAULT_REGION=us-east-1 \
    DYNAMODB_SNAPSHOTS_TABLE=market_snapshots \
    DYNAMODB_DECISIONS_TABLE=trade_decisions \
    CLOUDMAP_NAMESPACE=trading.local \
    MCP_SERVICE_NAME=mcp-server

# Create non-root user for security
RUN groupadd --gid 1000 agent && \
    useradd --uid 1000 --gid 1000 --create-home agent

# Set working directory
WORKDIR /app

# Install dependencies first (leverage Docker layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy agent source code
COPY . /app/agent/

# Switch to non-root user
USER agent

# Health check - verify Python can import the agent module
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import agent.main" || exit 1

# Run the agent module
ENTRYPOINT ["python", "-m", "agent.main"]
