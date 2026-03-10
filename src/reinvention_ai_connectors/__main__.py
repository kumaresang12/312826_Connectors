"""
Main entry point for running the connectors application
"""
import uvicorn
from reinvention_ai_connectors.main import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8004,
        reload=False,
        log_level="info"
    )
