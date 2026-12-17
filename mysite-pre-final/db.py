import sqlite3
import os
import re
from datetime import datetime, date

DB_PATH = os.path.join(os.path.dirname(__file__), "volunteer_center.db")

class FakeMySQLError(Exception):
    def __init__(self, msg):
        self.msg = msg
        super().__init__(msg)

class MySQLToSQLiteCursor:
    def __init__(self, conn):
        self.conn = conn
        self.cur = conn.cursor()
        self._proc_results = []

    def _adapt_sql(self, sql):
        sql = sql.replace("%s", "?")
        sql = re.sub(r"CURDATE\(\)", "date('now')", sql, flags=re.IGNORECASE)
        sql = re.sub(r"GetBeneficiaryAge\(([^)]+)\)", r"CAST((julianday('now') - julianday(\1)) / 365.25 AS INT)", sql)
        sql = re.sub(r"GetServicesCount\(([^)]+)\)", r"(SELECT COUNT(*) FROM services_provided WHERE beneficiary_id = \1)", sql)
        sql = re.sub(r"GetInventoryStatus\(([^)]+)\)", r"CASE WHEN \1 <= 50 THEN 'Критично мало' ELSE 'Норма' END", sql)
        sql = re.sub(r"GetTotalVolunteerHours\(([^)]+)\)", r"(SELECT COALESCE(SUM(volunteer_hours), 0) FROM event_volunteers WHERE volunteer_id = \1)", sql)
        sql = re.sub(r"GetEventDuration\(([^,]+),\s*([^)]+)\)", r"CAST(julianday(\2) - julianday(\1) + 1 AS INT)", sql)
        return sql

    def execute(self, sql, params=None):
        sql_adapted = self._adapt_sql(sql)
        try:
            if params is not None:
                self.cur.execute(sql_adapted, params)
            else:
                self.cur.execute(sql_adapted)
        except sqlite3.IntegrityError as e:
            raise FakeMySQLError(str(e))

    def callproc(self, proc_name, args=()):
        self._proc_results = []
        sub = MySQLToSQLiteCursor(self.conn)
        if proc_name == "GetTopDonors":
            sub.execute("""
                SELECT d.organization_name, d.donor_type, SUM(dn.quantity) AS total_items_donated
                FROM donors d JOIN donations dn ON d.id = dn.donor_id
                GROUP BY d.id, d.organization_name, d.donor_type
                ORDER BY total_items_donated DESC LIMIT ?
            """, (args[0],))
            self._proc_results = [sub]
        elif proc_name == "GetUnservedBeneficiaries":
            sub.execute("""
                SELECT full_name, phone, vulnerability_category FROM beneficiaries
                WHERE id NOT IN (SELECT beneficiary_id FROM services_provided)
            """)
            self._proc_results = [sub]
        elif proc_name == "AddBonusHours":
            sub.execute("UPDATE event_volunteers SET volunteer_hours = volunteer_hours + ? WHERE role = ?", (args[1], args[0]))
        elif proc_name == "CleanOldPlannedEvents":
            sub.execute("DELETE FROM events WHERE status = 'Планується' AND start_date < date('now', ?)", (f"-{args[0]} days",))

    def stored_results(self):
        return self._proc_results

    def fetchall(self):
        return [dict(row) for row in self.cur.fetchall()]

    def fetchone(self):
        row = self.cur.fetchone()
        return dict(row) if row else None

    def close(self):
        self.cur.close()

class MySQLToSQLiteConn:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")

    def cursor(self, dictionary=True):
        return MySQLToSQLiteCursor(self.conn)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()

def get_db_connection():
    if not os.path.exists(DB_PATH):
        init_sqlite_db()
    return MySQLToSQLiteConn(DB_PATH)

def init_sqlite_db():
    sql_file = os.path.join(os.path.dirname(__file__), "volunteer_center.sql")
    raw = open(sql_file, encoding="utf-8").read()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE beneficiaries (id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT, registration_date TEXT, birth_date TEXT, gender TEXT, phone TEXT, registered_address TEXT, actual_address TEXT, vulnerability_category TEXT, primary_need TEXT);
        CREATE TABLE donors (id INTEGER PRIMARY KEY AUTOINCREMENT, organization_name TEXT, contact_person TEXT, phone TEXT, email TEXT, donor_type TEXT);
        CREATE TABLE donations (id INTEGER PRIMARY KEY AUTOINCREMENT, donor_id INTEGER REFERENCES donors(id), donation_date TEXT, resource_type TEXT, description TEXT, quantity INTEGER);
        CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, start_date TEXT, end_date TEXT, status TEXT);
        CREATE TABLE volunteers (id INTEGER PRIMARY KEY AUTOINCREMENT, volunteer_card_number TEXT, last_name TEXT, first_name TEXT, middle_name TEXT, phone TEXT, email TEXT, birth_date TEXT, gender TEXT, blood_type TEXT, priority_profile TEXT, city TEXT, education TEXT, has_driver_license INTEGER, is_employee INTEGER);
        CREATE TABLE event_volunteers (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER REFERENCES events(id), volunteer_id INTEGER REFERENCES volunteers(id), role TEXT, volunteer_hours INTEGER);
        CREATE TABLE inventory (id INTEGER PRIMARY KEY AUTOINCREMENT, item_name TEXT, category TEXT, quantity INTEGER CHECK(quantity >= 0), unit TEXT, last_updated TEXT);
        CREATE TABLE services_provided (id INTEGER PRIMARY KEY AUTOINCREMENT, beneficiary_id INTEGER REFERENCES beneficiaries(id), activity_direction TEXT, service_date TEXT, comments TEXT);

        CREATE VIEW view_beneficiary_history AS SELECT b.full_name, b.vulnerability_category, sp.activity_direction, sp.service_date FROM beneficiaries b JOIN services_provided sp ON b.id = sp.beneficiary_id;
        CREATE VIEW view_event_statistics AS SELECT e.title, e.start_date, COUNT(ev.volunteer_id) AS volunteers_count, SUM(ev.volunteer_hours) AS total_hours FROM events e LEFT JOIN event_volunteers ev ON e.id = ev.event_id GROUP BY e.id, e.title, e.start_date;
        CREATE VIEW view_inventory_summary AS SELECT category, SUM(quantity) AS total_items FROM inventory GROUP BY category;
        CREATE VIEW view_primary_needs_stats AS SELECT primary_need, COUNT(id) AS requests_count FROM beneficiaries GROUP BY primary_need ORDER BY requests_count DESC;
        CREATE VIEW view_volunteer_activity AS SELECT v.last_name, v.first_name, COUNT(ev.event_id) AS events_attended FROM volunteers v JOIN event_volunteers ev ON v.id = ev.volunteer_id GROUP BY v.id, v.last_name, v.first_name;

        CREATE TRIGGER trg_check_event_dates BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'Помилка: Дата закінчення не може бути раніше дати початку!') WHERE NEW.end_date < NEW.start_date; END;
        CREATE TRIGGER trg_prevent_negative_inventory BEFORE UPDATE ON inventory BEGIN SELECT RAISE(ABORT, 'Помилка: Кількість товару не може бути відємною!') WHERE NEW.quantity < 0; END;
        CREATE TRIGGER trg_update_inv_date AFTER UPDATE ON inventory BEGIN UPDATE inventory SET last_updated = date('now') WHERE id = NEW.id; END;
    """)
    for stmt in re.findall(r"INSERT INTO `[^;]+;", raw, flags=re.DOTALL):
        clean = stmt.replace("`", "").replace("\\'", "''").replace('\\"', '"')
        cur.execute(clean)
    conn.commit()
    conn.close()