#!/usr/bin/env python3
"""Build examples/sample_company.db — a small demo dataset to try the app on.

Not used by the application or the tests; a convenience for the user guide.
Run from the repo root:  python3 examples/make_sample_db.py
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

OUT = Path(__file__).resolve().parent / "sample_company.db"


def main() -> None:
    if OUT.exists():
        OUT.unlink()
    con = sqlite3.connect(OUT)
    con.executescript(
        """
        CREATE TABLE departments (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, location TEXT
        );
        CREATE TABLE employees (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            dept_id INTEGER REFERENCES departments(id),
            role TEXT, salary REAL, hire_date TEXT, is_active INTEGER
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            employee_id INTEGER REFERENCES employees(id),
            customer TEXT, amount REAL, status TEXT, order_date TEXT
        );

        INSERT INTO departments VALUES
            (1,'Engineering','Bengaluru'),(2,'Sales','Mumbai'),
            (3,'Support','Chennai'),(4,'Finance','Bengaluru');

        INSERT INTO employees VALUES
            (1,'Alice Rao',1,'Senior Engineer',135000.0,'2019-04-01',1),
            (2,'Bob Kumar',1,'Engineer',98000.0,'2021-07-15',1),
            (3,'Cara Nair',2,'Sales Lead',110000.0,'2018-01-10',1),
            (4,'Dan Iyer',2,'Account Manager',76000.0,'2022-03-05',1),
            (5,'Eve Sharma',3,'Support Specialist',58000.0,'2023-02-20',1),
            (6,'Farid Khan',3,'Support Lead',72000.0,'2020-09-01',1),
            (7,'Gita Menon',4,'Accountant',80000.0,'2017-11-11',1),
            (8,'Hari Das',1,'Engineer',95000.0,'2022-08-30',0);

        INSERT INTO orders VALUES
            (1,1,'Acme Corp',12500.5,'paid','2024-01-12'),
            (2,1,'Globex',4300.0,'paid','2024-02-03'),
            (3,2,'Initech',2750.0,'pending','2024-02-20'),
            (4,3,'Umbrella',18900.0,'paid','2024-03-01'),
            (5,3,'Acme Corp',6200.0,'paid','2024-03-15'),
            (6,4,'Stark Industries',980.0,'cancelled','2024-04-02'),
            (7,6,'Wayne Enterprises',5400.0,'paid','2024-04-18'),
            (8,1,'Globex',3100.0,'pending','2024-05-06');
        """)
    con.commit()
    con.close()
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
