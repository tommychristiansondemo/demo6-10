# MCP Server Dockerfile - FastMCP trading tools container
FROM python:3.11-slim AS base

# Prevent Python from buffering stdout/stderr
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Default environment variables for AWS and application config
ENV AWS_DEFAULT_REGION=us-east-1 \
    SCHWAB_TOKEN_PATH="" \
    S3_BUCKET="" \
    SCHWAB_ACCOUNT_HASH="" \
    SCHWAB_API_KEY="" \
    SCHWAB_SECRET="" \
    SCHWAB_CALLBACK_URL=""

# Create non-root user for security
RUN groupadd --gid 1000 mcpserver && \
    useradd --uid 1000 --gid 1000 --create-home mcpserver

# Set working directory
WORKDIR /app

# Install dependencies first (leverage Docker layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy MCP server source code
COPY . /app/mcp_server/

# Switch to non-root user
USER mcpserver

# Expose the SSE server port
EXPOSE 8000

# Health check - verify Python can import the MCP server module
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import mcp_server.main" || exit 1

# Run the MCP server module
ENTRYPOINT ["python", "-m", "mcp_server.main"]
