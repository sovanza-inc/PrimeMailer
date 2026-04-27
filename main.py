"""
PrimeEmails - Sales Email Pipeline
Main entry point: starts the API server.
"""
import uvicorn
import os
from dotenv import load_dotenv

load_dotenv()

from src.core.database import init_db


def main():
    # Initialize database
    init_db()
    print("PrimeEmails pipeline initialized.")
    print("Starting API server...")

    uvicorn.run(
        "src.api.routes:app",
        host=os.getenv("API_HOST", "0.0.0.0"),
        port=int(os.getenv("API_PORT", "8000")),
        reload=True,
    )


if __name__ == "__main__":
    main()
