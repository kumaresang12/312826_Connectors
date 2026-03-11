"""
Manual script to initialize, drop, or reset database tables.:
    python -m connectors.data_models.db_init init    # Create all tables
    python -m connectors.data_models.db_init drop    # Drop all tables (WARNING!)
    python -m connectors.data_models.db_init reset   # Drop and recreate all tables
"""

import sys
from reinvention_ai_connectors.data_models import init_db, drop_db, Base, engine


def show_tables():
    """Display all tables that will be created/dropped"""
    tables = Base.metadata.tables.keys()
    print("\nTables:")
    for table in sorted(tables):
        print(f"  - {table}")
    print()


def initialize_database():
    """Initialize database by creating all tables"""
    print("Initializing database...")
    print(f"Database URL: {engine.url}")
    show_tables()
    
    confirm = input("Create these tables? (yes/no): ")
    if confirm.lower() == 'yes':
        init_db()
        print("✓ Database initialized successfully!")
    else:
        print("Cancelled.")


def drop_database():
    """Drop all tables from database"""
    print("WARNING: This will delete all data!")
    print(f"Database URL: {engine.url}")
    show_tables()
    
    confirm = input("Drop these tables? Type 'DELETE ALL DATA' to confirm: ")
    if confirm == 'DELETE ALL DATA':
        drop_db()
        print("✓ Database dropped successfully!")
    else:
        print("Cancelled.")


def reset_database():
    """Drop and recreate all tables"""
    print("WARNING: This will delete all data and recreate tables!")
    print(f"Database URL: {engine.url}")
    show_tables()
    
    confirm = input("Reset database? Type 'DELETE ALL DATA' to confirm: ")
    if confirm == 'DELETE ALL DATA':
        drop_db()
        print("✓ Dropped existing tables")
        init_db()
        print("✓ Recreated tables")
        print("✓ Database reset successfully!")
    else:
        print("Cancelled.")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    
    command = sys.argv[1].lower()
    
    if command == 'init':
        initialize_database()
    elif command == 'drop':
        drop_database()
    elif command == 'reset':
        reset_database()
    else:
        print(f"Unknown command: {command}")
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
