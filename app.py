from flask import Flask, render_template, request, redirect, url_for, session, flash
from functools import wraps
from db import get_db_connection, FakeMySQLError

app = Flask(__name__)
app.secret_key = "volunteer_center_if_secret_key"

USERS = {
    "admin": {
        "password": "123",
        "role_code": "admin",
        "role_label": "Фахівець ІФМО ТЧХУ",
        "name": "Кушнір Марія"
    },
    "volunteer": {
        "password": "123",
        "role_code": "volunteer",
        "role_label": "Лідер волонтерів",
        "name": "Туранський Іван"
    }
}

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("role_code") != "admin":
            flash("Доступ до складу та бази донорів дозволено лише фахівцям ІФМО ТЧХУ!", "warning")
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return decorated

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        user = USERS.get(username)
        if user and user["password"] == password:
            session["user"] = username
            session["role_code"] = user["role_code"]
            session["role_label"] = user["role_label"]
            session["name"] = user["name"]
            return redirect(url_for("dashboard"))
        flash("Невірний логін або пароль!", "danger")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM view_inventory_summary")
    inventory_stats = cursor.fetchall()

    cursor.execute("SELECT * FROM view_primary_needs_stats")
    needs_stats = cursor.fetchall()

    cursor.execute("SELECT * FROM view_event_statistics ORDER BY start_date DESC LIMIT 5")
    recent_events = cursor.fetchall()

    cursor.callproc("GetTopDonors", [5])
    top_donors = []
    for result in cursor.stored_results():
        top_donors = result.fetchall()

    cursor.callproc("GetUnservedBeneficiaries")
    unserved_list = []
    for result in cursor.stored_results():
        unserved_list = result.fetchall()

    cursor.execute("SELECT COUNT(*) AS total FROM beneficiaries")
    ben_count = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(*) AS total FROM volunteers")
    vol_count = cursor.fetchone()["total"]

    cursor.close()
    conn.close()

    return render_template(
        "dashboard.html",
        inventory_stats=inventory_stats,
        needs_stats=needs_stats,
        recent_events=recent_events,
        top_donors=top_donors,
        unserved_list=unserved_list[:8],
        unserved_total=len(unserved_list),
        ben_count=ben_count,
        vol_count=vol_count
    )

@app.route("/beneficiaries", methods=["GET", "POST"])
@login_required
def beneficiaries():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == "POST" and "add_beneficiary" in request.form:
        sql = """
            INSERT INTO beneficiaries (full_name, birth_date, gender, phone, registered_address, actual_address, vulnerability_category, primary_need)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """
        vals = (
            request.form["full_name"].strip(),
            request.form["birth_date"] or None,
            request.form["gender"],
            request.form["phone"].strip(),
            request.form["registered_address"].strip(),
            request.form["actual_address"].strip(),
            request.form["vulnerability_category"],
            request.form["primary_need"]
        )
        cursor.execute(sql, vals)
        conn.commit()
        flash("Нового бенефіціара успішно зареєстровано в базі ІФМО ТЧХУ!", "success")
        return redirect(url_for("beneficiaries"))

    if request.method == "POST" and "add_service" in request.form:
        sql = """
            INSERT INTO services_provided (beneficiary_id, activity_direction, service_date, comments)
            VALUES (%s, %s, CURDATE(), %s)
        """
        cursor.execute(sql, (
            request.form["beneficiary_id"],
            request.form["activity_direction"],
            request.form["comments"].strip()
        ))
        conn.commit()
        flash("Факт надання послуги успішно зафіксовано!", "success")
        return redirect(url_for("beneficiaries"))

    if request.method == "POST" and "delete_beneficiary" in request.form:
        ben_id = request.form["ben_id"]
        try:
            cursor.execute("DELETE FROM beneficiaries WHERE id = %s", (ben_id,))
            conn.commit()
            flash("Картку бенефіціара без наданих послуг видалено.", "success")
        except FakeMySQLError:
            conn.rollback()
            flash("Блокування СУБД: неможливо видалити бенефіціара, за яким вже закріплена історія отриманої допомоги!", "danger")
        return redirect(url_for("beneficiaries"))

    search = request.args.get("search", "").strip()
    if search:
        cursor.execute("""
            SELECT *, GetBeneficiaryAge(birth_date) AS age, GetServicesCount(id) AS services_count
            FROM beneficiaries
            WHERE full_name LIKE %s OR phone LIKE %s
            ORDER BY id DESC
        """, (f"%{search}%", f"%{search}%"))
    else:
        cursor.execute("""
            SELECT *, GetBeneficiaryAge(birth_date) AS age, GetServicesCount(id) AS services_count
            FROM beneficiaries
            ORDER BY id DESC LIMIT 40
        """)
    people = cursor.fetchall()

    cursor.execute("SELECT id, full_name, phone FROM beneficiaries ORDER BY full_name ASC")
    all_beneficiaries = cursor.fetchall()

    cursor.execute("SELECT * FROM view_beneficiary_history ORDER BY service_date DESC LIMIT 12")
    recent_services = cursor.fetchall()

    cursor.close()
    conn.close()
    return render_template(
        "beneficiaries.html",
        people=people,
        all_beneficiaries=all_beneficiaries,
        recent_services=recent_services,
        search=search
    )

@app.route("/inventory", methods=["GET", "POST"])
@login_required
@admin_required
def inventory():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == "POST" and "update_stock" in request.form:
        item_id = request.form["item_id"]
        delta = int(request.form["delta"])
        try:
            cursor.execute("UPDATE inventory SET quantity = quantity + %s WHERE id = %s", (delta, item_id))
            conn.commit()
            flash("Залишок позиції на складі оновлено (дату оновлено тригером БД)!", "success")
        except FakeMySQLError as err:
            conn.rollback()
            flash(f"Блокування тригером СУБД: {err.msg}", "danger")
        return redirect(url_for("inventory"))

    if request.method == "POST" and "add_item" in request.form:
        sql = """
            INSERT INTO inventory (item_name, category, quantity, unit, last_updated)
            VALUES (%s, %s, %s, %s, CURDATE())
        """
        cursor.execute(sql, (
            request.form["item_name"].strip(),
            request.form["category"],
            int(request.form["quantity"]),
            request.form["unit"]
        ))
        conn.commit()
        flash("Нову позицію додано до складського обліку!", "success")
        return redirect(url_for("inventory"))

    if request.method == "POST" and "add_donor" in request.form:
        sql = """
            INSERT INTO donors (organization_name, contact_person, phone, email, donor_type)
            VALUES (%s, %s, %s, %s, %s)
        """
        cursor.execute(sql, (
            request.form["organization_name"].strip(),
            request.form["contact_person"].strip(),
            request.form["phone"].strip(),
            request.form["email"].strip(),
            request.form["donor_type"]
        ))
        conn.commit()
        flash("Нового партнера-донора успішно зареєстровано!", "success")
        return redirect(url_for("inventory"))

    if request.method == "POST" and "add_donation" in request.form:
        sql = """
            INSERT INTO donations (donor_id, donation_date, resource_type, description, quantity)
            VALUES (%s, CURDATE(), %s, %s, %s)
        """
        cursor.execute(sql, (
            request.form["donor_id"],
            request.form["resource_type"],
            request.form["description"].strip(),
            int(request.form["quantity"])
        ))
        conn.commit()
        flash("Надходження від донора зафіксовано в журналі!", "success")
        return redirect(url_for("inventory"))

    cursor.execute("SELECT *, GetInventoryStatus(quantity) AS stock_status FROM inventory ORDER BY category, item_name")
    items = cursor.fetchall()

    cursor.execute("SELECT * FROM donors ORDER BY organization_name ASC")
    donors_list = cursor.fetchall()

    cursor.execute("""
        SELECT dn.donation_date, d.organization_name, dn.resource_type, dn.description, dn.quantity
        FROM donations dn
        JOIN donors d ON dn.donor_id = d.id
        ORDER BY dn.id DESC LIMIT 15
    """)
    donations = cursor.fetchall()

    cursor.close()
    conn.close()
    return render_template("inventory.html", items=items, donors=donors_list, donations=donations)

@app.route("/volunteers", methods=["GET", "POST"])
@login_required
def volunteers():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == "POST" and "add_event" in request.form:
        try:
            sql = "INSERT INTO events (title, start_date, end_date, status) VALUES (%s, %s, %s, %s)"
            cursor.execute(sql, (
                request.form["title"].strip(),
                request.form["start_date"],
                request.form["end_date"],
                request.form["status"]
            ))
            conn.commit()
            flash("Новий захід ІФМО ТЧХУ додано до календаря!", "success")
        except FakeMySQLError as err:
            conn.rollback()
            flash(f"Блокування тригером БД: {err.msg}", "danger")
        return redirect(url_for("volunteers"))

    if request.method == "POST" and "assign_volunteer" in request.form:
        sql = "INSERT INTO event_volunteers (event_id, volunteer_id, role, volunteer_hours) VALUES (%s, %s, %s, %s)"
        cursor.execute(sql, (
            request.form["event_id"],
            request.form["volunteer_id"],
            request.form["role"].strip(),
            int(request.form["volunteer_hours"])
        ))
        conn.commit()
        flash("Волонтера успішно закріплено за заходом!", "success")
        return redirect(url_for("volunteers"))

    if request.method == "POST" and "bonus_hours" in request.form:
        if session.get("role_code") != "admin":
            flash("Нараховувати бонусні години може лише фахівець ІФМО ТЧХУ!", "warning")
            return redirect(url_for("volunteers"))
        role_name = request.form["role_name"].strip()
        hours = int(request.form["hours"])
        cursor.callproc("AddBonusHours", [role_name, hours])
        conn.commit()
        flash(f"Процедурою AddBonusHours нараховано +{hours} год. для ролі «{role_name}»!", "success")
        return redirect(url_for("volunteers"))

    if request.method == "POST" and "clean_events" in request.form:
        if session.get("role_code") != "admin":
            flash("Очищення календаря доступне лише фахівцям!", "warning")
            return redirect(url_for("volunteers"))
        cursor.callproc("CleanOldPlannedEvents", [30])
        conn.commit()
        flash("Застарілі невиконані заходи (понад 30 днів) очищено процедурою БД!", "info")
        return redirect(url_for("volunteers"))

    profile_filter = request.args.get("profile", "")
    if profile_filter:
        cursor.execute("""
            SELECT *, GetTotalVolunteerHours(id) AS total_hours
            FROM volunteers
            WHERE priority_profile = %s
            ORDER BY last_name ASC
        """, (profile_filter,))
    else:
        cursor.execute("""
            SELECT *, GetTotalVolunteerHours(id) AS total_hours
            FROM volunteers
            ORDER BY id ASC
        """)
    vols = cursor.fetchall()

    cursor.execute("SELECT id, volunteer_card_number, last_name, first_name FROM volunteers ORDER BY last_name ASC")
    all_vols = cursor.fetchall()

    cursor.execute("SELECT *, GetEventDuration(start_date, end_date) AS duration_days FROM events ORDER BY start_date DESC")
    events = cursor.fetchall()

    cursor.execute("""
        SELECT role, COUNT(*) AS entries_count
        FROM event_volunteers
        GROUP BY role
        ORDER BY role ASC
    """)
    roles_list = cursor.fetchall()

    cursor.execute("""
        SELECT ev.id, e.title AS event_title, v.last_name, v.first_name, v.volunteer_card_number, ev.role, ev.volunteer_hours
        FROM event_volunteers ev
        JOIN events e ON ev.event_id = e.id
        JOIN volunteers v ON ev.volunteer_id = v.id
        ORDER BY ev.id DESC LIMIT 15
    """)
    participation_log = cursor.fetchall()

    cursor.close()
    conn.close()
    return render_template(
        "volunteers.html",
        volunteers=vols,
        all_vols=all_vols,
        events=events,
        roles_list=roles_list,
        participation_log=participation_log,
        profile_filter=profile_filter
    )

if __name__ == "__main__":
    app.run(debug=True)