import sqlite3
import secrets
import os
import re
import json
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from rag_engine import (
    sync_faq_to_vector_db,
    delete_faq_from_vector_db,
    query_faq_assistant,
    rank_best_assignee
)

try:
    from google import genai
except ImportError:
    genai = None

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'super_secret_internship_key_change_in_production')
app.permanent_session_lifetime = timedelta(minutes=30)
DATABASE = 'database.db'

def get_db_connection():
    db_path = app.config.get('DATABASE', DATABASE)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn

# --- Dual-Mode Enterprise Email Dispatcher (Live SMTP + Safe Demo Fallback) ---
def send_credential_email(recipient_email, employee_name, username, temp_password, reason="New Portal Account Provisioned"):
    if not recipient_email:
        return "No email on file (credentials displayed in IT table)"

    smtp_host = os.environ.get('SMTP_HOST', 'smtp.gmail.com')
    smtp_port = int(os.environ.get('SMTP_PORT', '587'))
    smtp_user = os.environ.get('SMTP_USER', '').strip()
    smtp_pass = os.environ.get('SMTP_PASS', '').strip()

    subject = f"[Enterprise Portal] {reason} - Action Required"
    body = (
        f"Hello {employee_name or username},\n\n"
        f"Your corporate Employee Portal credentials are ready:\n"
        f"  - Portal URL: http://127.0.0.1:5000/login\n"
        f"  - Username: {username}\n"
        f"  - Temporary Password: {temp_password}\n\n"
        f"Security Notice: You will be required to set a personal password immediately upon your first sign-in.\n\n"
        f"Regards,\nIT Identity & Access Management"
    )

    if smtp_user and smtp_pass:
        try:
            msg = EmailMessage()
            msg['Subject'] = subject
            msg['From'] = smtp_user
            msg['To'] = recipient_email
            msg.set_content(body)

            with smtplib.SMTP(smtp_host, smtp_port, timeout=8) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
            return f"Sent via SMTP to {recipient_email}"
        except Exception as e:
            print(f"\n[EMAIL FALLBACK - SMTP ERROR: {e}]\nTo: {recipient_email}\nSubject: {subject}\n{body}\n")
            return f"Logged to IT Dispatch Console for {recipient_email} (SMTP offline)"
    else:
        print(f"\n================ [IT EMAIL DISPATCH] ================\nTo: {recipient_email}\nSubject: {subject}\n{body}\n=====================================================\n")
        return f"Dispatched to {recipient_email} (Demo Console)"

def init_db():
    conn = get_db_connection()
    
    # 1. Employees Table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS employees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            department TEXT NOT NULL,
            role TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 2. Authenticated Users Table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            department TEXT NOT NULL,
            role TEXT NOT NULL,
            employee_id INTEGER,
            must_change_password INTEGER NOT NULL DEFAULT 0,
            temp_password TEXT
        )
    ''')

    user_cols = [row['name'] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
    if 'employee_id' not in user_cols:
        conn.execute('ALTER TABLE users ADD COLUMN employee_id INTEGER')
    if 'must_change_password' not in user_cols:
        conn.execute('ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0')
    if 'temp_password' not in user_cols:
        conn.execute('ALTER TABLE users ADD COLUMN temp_password TEXT')

    # 3. Session Authentication Logs
    conn.execute('''
        CREATE TABLE IF NOT EXISTS login_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            department TEXT NOT NULL,
            login_time TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    ''')

    # 4. Enterprise Mutation Audit Trail
    conn.execute('''
        CREATE TABLE IF NOT EXISTS audit_mutations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type TEXT NOT NULL,
            actor_username TEXT NOT NULL,
            actor_department TEXT NOT NULL,
            target_employee_id INTEGER,
            details TEXT NOT NULL,
            timestamp TEXT NOT NULL
        )
    ''')

    # 5. Knowledge Base / FAQ Table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS faqs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')

    # 6. IT Access Provisioning Queue
    conn.execute('''
        CREATE TABLE IF NOT EXISTS provisioning_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            employee_name TEXT NOT NULL,
            employee_email TEXT NOT NULL,
            department TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            created_at TEXT NOT NULL
        )
    ''')

    # 7. IT Password Reset Ticket Queue
    conn.execute('''
        CREATE TABLE IF NOT EXISTS password_reset_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            note TEXT,
            status TEXT NOT NULL DEFAULT 'Pending',
            created_at TEXT NOT NULL
        )
    ''')

    # 8. Phase 3: Smart Task Manager Table
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            assigned_to TEXT NOT NULL,
            department TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'Medium',
            due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    ''')

    user_count = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    if user_count == 0:
        seed_users = [
            ('admin_hr', generate_password_hash('hr123'), 'HR', 'HR Admin', None, 0, None),
            ('admin_it', generate_password_hash('it123'), 'IT', 'IT Admin', None, 0, None),
            ('eng_user', generate_password_hash('eng123'), 'Engineering', 'Employee', None, 0, None),
            ('ops_user', generate_password_hash('ops123'), 'Operations', 'Employee', None, 0, None)
        ]
        conn.executemany(
            'INSERT INTO users (username, password_hash, department, role, employee_id, must_change_password, temp_password) VALUES (?, ?, ?, ?, ?, ?, ?)',
            seed_users
        )

    faq_count = conn.execute('SELECT COUNT(*) FROM faqs').fetchone()[0]
    if faq_count == 0:
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        starter_faqs = [
            ('HR Policy', 'How many annual and sick leaves do employees get?', 'Full-time employees receive 18 days of paid annual leave and 10 days of paid sick leave per calendar year.', now_str),
            ('IT & Security', 'How do I reset my corporate password or request VPN access?', 'You can rotate your portal password anytime via the Profile tab. For VPN access, raise a ticket with IT Admin.', now_str),
            ('Compliance', 'What happens to employee records when someone resigns?', 'Under PDPA data retention rules, records are soft-deleted to preserve tenure history. Re-hires receive a fresh employee ID.', now_str)
        ]
        for cat, q, a, ts in starter_faqs:
            cur = conn.cursor()
            cur.execute('INSERT INTO faqs (category, question, answer, updated_at) VALUES (?, ?, ?, ?)', (cat, q, a, ts))
            sync_faq_to_vector_db(cur.lastrowid, q, a, cat, app.config.get('VECTOR_DIR', './chroma_faq_db'))

    all_faqs = conn.execute('SELECT id, category, question, answer FROM faqs').fetchall()
    for row in all_faqs:
        sync_faq_to_vector_db(row['id'], row['question'], row['answer'], row['category'], app.config.get('VECTOR_DIR', './chroma_faq_db'))
    conn.commit()
    conn.close()

with app.app_context():
    init_db()

# --- Audit Helper Function ---
def log_mutation(action_type, target_emp_id, details):
    conn = get_db_connection()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn.execute(
        '''INSERT INTO audit_mutations 
           (action_type, actor_username, actor_department, target_employee_id, details, timestamp) 
           VALUES (?, ?, ?, ?, ?, ?)''',
        (
            action_type,
            session.get('username', 'SYSTEM'),
            session.get('department', 'UNKNOWN'),
            target_emp_id,
            details,
            now_str
        )
    )
    conn.commit()
    conn.close()

# --- Access Decorators ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Your session has expired or you are not logged in. Please sign in.', 'warning')
            return redirect(url_for('login'))
        if session.get('must_change_password') and request.endpoint not in ('profile', 'logout'):
            flash('Security Policy: Please update your temporary password before accessing the portal.', 'warning')
            return redirect(url_for('profile'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in first.', 'warning')
            return redirect(url_for('login'))
        if session.get('must_change_password'):
            flash('Security Policy: Please update your temporary password before accessing admin controls.', 'warning')
            return redirect(url_for('profile'))
        if session.get('department') not in ['HR', 'IT']:
            flash('Access Denied: Only HR and IT administrators can perform this action.', 'danger')
            return redirect(url_for('department_dashboard', dept_name=session.get('department')))
        return f(*args, **kwargs)
    return decorated_function

# --- Auth Routes ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']

        conn = get_db_connection()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()

        if user and check_password_hash(user['password_hash'], password):
            if user['department'] in ['HR', 'IT']:
                otp = f"{secrets.randbelow(900000) + 100000}"
                session['2fa_pending'] = {
                    'user_id': user['id'],
                    'username': user['username'],
                    'department': user['department'],
                    'role': user['role'],
                    'must_change_password': bool(user['must_change_password']),
                    'otp': otp
                }
                print(f"\n[2FA DISPATCH] Security passcode for {user['username']}: {otp}\n")
                flash(f"2FA Required (Demo OTP: {otp})", 'info')
                return redirect(url_for('verify_2fa'))

            session.permanent = True
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['department'] = user['department']
            session['role'] = user['role']
            session['must_change_password'] = bool(user['must_change_password'])

            conn = get_db_connection()
            current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            conn.execute(
                'INSERT INTO login_logs (user_id, username, department, login_time) VALUES (?, ?, ?, ?)',
                (user['id'], user['username'], user['department'], current_time)
            )
            conn.commit()
            conn.close()

            if session['must_change_password']:
                flash('First-Time Login: Please set your permanent password to activate your account.', 'warning')
                return redirect(url_for('profile'))

            flash(f"Welcome back, {user['username']}!", 'success')
            return redirect(url_for('department_dashboard', dept_name=user['department']))
        
        flash('Invalid username or password.', 'danger')

    return render_template('login.html')

@app.route('/verify-2fa', methods=['GET', 'POST'])
def verify_2fa():
    if '2fa_pending' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        entered_otp = request.form.get('otp', '').strip()
        pending = session['2fa_pending']

        if entered_otp == pending['otp']:
            session.permanent = True
            session['user_id'] = pending['user_id']
            session['username'] = pending['username']
            session['department'] = pending['department']
            session['role'] = pending['role']
            session['must_change_password'] = pending.get('must_change_password', False)
            session.pop('2fa_pending', None)

            conn = get_db_connection()
            current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            conn.execute(
                'INSERT INTO login_logs (user_id, username, department, login_time) VALUES (?, ?, ?, ?)',
                (session['user_id'], session['username'], session['department'], current_time)
            )
            conn.commit()
            conn.close()

            if session['must_change_password']:
                flash('Two-step verification complete. Please update your temporary password now.', 'warning')
                return redirect(url_for('profile'))

            flash('Two-step verification successful.', 'success')
            return redirect(url_for('department_dashboard', dept_name=session['department']))
        
        flash('Incorrect passcode. Please try again.', 'danger')

    return render_template('verify_2fa.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out successfully.', 'info')
    return redirect(url_for('login'))

@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'POST':
        current_password = request.form['current_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']

        conn = get_db_connection()
        user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()

        if not check_password_hash(user['password_hash'], current_password):
            flash('Current password entered is incorrect.', 'danger')
        elif len(new_password) < 5:
            flash('New password must be at least 5 characters long.', 'warning')
        elif new_password != confirm_password:
            flash('New password and confirmation password do not match.', 'danger')
        else:
            hashed_new = generate_password_hash(new_password)
            conn.execute(
                'UPDATE users SET password_hash = ?, must_change_password = 0, temp_password = NULL WHERE id = ?',
                (hashed_new, session['user_id'])
            )
            conn.commit()
            session['must_change_password'] = False
            log_mutation('UPDATE_PASSWORD', session['user_id'], f"User {session['username']} rotated security credentials (temp password purged).")
            conn.close()
            flash('Your password has been updated successfully. Full portal access unlocked!', 'success')
            return redirect(url_for('department_dashboard', dept_name=session['department']))

        conn.close()
        return redirect(url_for('profile'))

    return render_template('profile.html')

@app.route('/')
@login_required
def root():
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/department/<dept_name>')
@login_required
def department_dashboard(dept_name):
    conn = get_db_connection()
    is_admin = session.get('department') in ['HR', 'IT']
    is_it = session.get('department') == 'IT'
    
    if is_admin:
        employees = conn.execute('SELECT * FROM employees WHERE is_active = 1 ORDER BY id DESC').fetchall()
    else:
        employees = conn.execute('SELECT * FROM employees WHERE department = ? AND is_active = 1 ORDER BY id DESC', (dept_name,)).fetchall()

    pending_requests = []
    reset_requests = []
    active_users = []
    all_active_employees = []
    if is_it:
        pending_requests = conn.execute("SELECT * FROM provisioning_requests WHERE status = 'Pending' ORDER BY id DESC").fetchall()
        reset_requests = conn.execute("SELECT * FROM password_reset_requests WHERE status = 'Pending' ORDER BY id DESC").fetchall()
        active_users = conn.execute('''
            SELECT u.id, u.username, u.department, u.role, u.must_change_password, u.temp_password,
                   MAX(l.login_time) AS last_login
            FROM users u
            LEFT JOIN login_logs l ON u.id = l.user_id
            GROUP BY u.id
            ORDER BY u.id ASC
        ''').fetchall()
        all_active_employees = conn.execute("SELECT id, name, email, department FROM employees WHERE is_active = 1 ORDER BY name ASC").fetchall()

    today_str = datetime.now().strftime('%Y-%m-%d')
    if is_admin:
        tasks = conn.execute('''
            SELECT *,
                   CASE WHEN status != 'Completed' AND due_date < ? THEN 1 ELSE 0 END AS is_overdue
            FROM tasks
            ORDER BY
                CASE status WHEN 'Completed' THEN 2 ELSE 1 END ASC,
                is_overdue DESC,
                CASE priority WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END ASC,
                due_date ASC
        ''', (today_str,)).fetchall()
        assignable_users = conn.execute('SELECT username, department FROM users ORDER BY username ASC').fetchall()
    else:
        tasks = conn.execute('''
            SELECT *,
                   CASE WHEN status != 'Completed' AND due_date < ? THEN 1 ELSE 0 END AS is_overdue
            FROM tasks
            WHERE department = ? OR assigned_to = ?
            ORDER BY
                CASE status WHEN 'Completed' THEN 2 ELSE 1 END ASC,
                is_overdue DESC,
                CASE priority WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END ASC,
                due_date ASC
        ''', (today_str, dept_name, session.get('username'))).fetchall()
        assignable_users = conn.execute('SELECT username, department FROM users WHERE department = ? ORDER BY username ASC', (dept_name,)).fetchall()

    conn.close()
    return render_template(
        'index.html',
        employees=employees,
        dept_name=dept_name,
        is_admin=is_admin,
        is_it=is_it,
        pending_requests=pending_requests,
        reset_requests=reset_requests,
        active_users=active_users,
        all_active_employees=all_active_employees,
        tasks=tasks,
        assignable_users=assignable_users
    )

# --- Employee Directory CRUD Operations ---
@app.route('/add', methods=['POST'])
@admin_required
def add_employee():
    name = request.form['name'].strip()
    email = request.form['email'].strip()
    department = request.form['department'].strip()
    role = request.form['role'].strip()

    conn = get_db_connection()
    existing_active = conn.execute('SELECT id FROM employees WHERE email = ? AND is_active = 1', (email,)).fetchone()

    if existing_active:
        flash(f'An active employee with email "{email}" already exists (ID #{existing_active["id"]}).', 'danger')
    else:
        cursor = conn.cursor()
        cursor.execute(
            'INSERT INTO employees (name, email, department, role, is_active) VALUES (?, ?, ?, ?, 1)',
            (name, email, department, role)
        )
        new_emp_id = cursor.lastrowid

        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn.execute('''
            INSERT INTO provisioning_requests (employee_id, employee_name, employee_email, department, requested_by, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'Pending', ?)
        ''', (new_emp_id, name, email, department, session['username'], now_str))
        conn.commit()
        
        log_mutation('CREATE_EMPLOYEE', new_emp_id, f"Onboarded {name} ({role}, {department})")
        flash(f'Employee {name} registered with ID #{new_emp_id}! IT Admin has been notified to issue login credentials.', 'success')

    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/edit/<int:id>', methods=['GET', 'POST'])
@admin_required
def edit(id):
    conn = get_db_connection()
    employee = conn.execute('SELECT * FROM employees WHERE id = ? AND is_active = 1', (id,)).fetchone()

    if not employee:
        conn.close()
        flash('Employee not found or inactive.', 'warning')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    if request.method == 'POST':
        name = request.form['name'].strip()
        email = request.form['email'].strip()
        department = request.form['department'].strip()
        role = request.form['role'].strip()

        collision = conn.execute(
            'SELECT id FROM employees WHERE email = ? AND id != ? AND is_active = 1', (email, id)
        ).fetchone()

        if collision:
            flash(f'Email "{email}" is currently used by active employee #{collision["id"]}.', 'danger')
        else:
            conn.execute(
                'UPDATE employees SET name = ?, email = ?, department = ?, role = ? WHERE id = ?',
                (name, email, department, role, id)
            )
            conn.commit()
            log_mutation('UPDATE_EMPLOYEE', id, f"Modified record #{id}: {name}, {role}, {department}")
            conn.close()
            flash('Employee details updated successfully.', 'success')
            return redirect(url_for('department_dashboard', dept_name=session['department']))

    conn.close()
    return render_template('edit.html', employee=employee)

@app.route('/delete/<int:id>', methods=['POST'])
@admin_required
def delete(id):
    conn = get_db_connection()
    emp = conn.execute('SELECT name, department FROM employees WHERE id = ?', (id,)).fetchone()
    conn.execute('UPDATE employees SET is_active = 0 WHERE id = ?', (id,))
    conn.execute("UPDATE provisioning_requests SET status = 'Cancelled' WHERE employee_id = ? AND status = 'Pending'", (id,))

    linked_user = conn.execute('SELECT id, username FROM users WHERE employee_id = ?', (id,)).fetchone()
    revoked_msg = ""
    if linked_user and linked_user['username'] != session.get('username'):
        conn.execute('DELETE FROM users WHERE id = ?', (linked_user['id'],))
        revoked_msg = f" Linked portal login '{linked_user['username']}' automatically revoked."

    conn.commit()
    conn.close()

    emp_name = emp['name'] if emp else 'Unknown'
    log_mutation('SOFT_DELETE_EMPLOYEE', id, f"Soft-deleted employee #{id} ({emp_name}).{revoked_msg}")
    flash(f'Employee #{id} deactivated.{revoked_msg}', 'info')
    return redirect(url_for('department_dashboard', dept_name=session['department']))

# --- Enterprise Governance Audit View ---
@app.route('/audit/governance')
@admin_required
def view_governance_logs():
    conn = get_db_connection()
    mutation_logs = conn.execute('SELECT * FROM audit_mutations ORDER BY id DESC LIMIT 50').fetchall()
    conn.close()
    return render_template('governance_logs.html', logs=mutation_logs)

@app.route('/audit/logins')
@admin_required
def view_login_logs():
    conn = get_db_connection()
    logs = conn.execute('SELECT * FROM login_logs ORDER BY id DESC LIMIT 50').fetchall()
    conn.close()
    return render_template('logs.html', logs=logs)

# --- AI & Digital Transformation Analytics Endpoint ---
@app.route('/api/v1/workforce-summary', methods=['GET'])
@login_required
def workforce_ai_summary():
    conn = get_db_connection()
    total_active = conn.execute('SELECT COUNT(*) FROM employees WHERE is_active = 1').fetchone()[0]
    total_inactive = conn.execute('SELECT COUNT(*) FROM employees WHERE is_active = 0').fetchone()[0]
    total_all_time = total_active + total_inactive
    
    dept_rows = conn.execute('''
        SELECT department, COUNT(*) as headcount 
        FROM employees 
        WHERE is_active = 1 
        GROUP BY department
    ''').fetchall()
    dept_breakdown = {row['department']: row['headcount'] for row in dept_rows}

    rehire_query = conn.execute('''
        SELECT email, COUNT(id) as tenure_count 
        FROM employees 
        GROUP BY email 
        HAVING COUNT(id) > 1
    ''').fetchall()
    rehire_count = len(rehire_query)
    conn.close()

    attrition_rate_pct = round((total_inactive / total_all_time * 100), 2) if total_all_time > 0 else 0.0

    ai_context_prompt = (
        f"Workforce Telemetry Snapshot: Total Active Headcount is {total_active} across {len(dept_breakdown)} operational departments. "
        f"Current historical turnover count is {total_inactive} with an attrition rate of {attrition_rate_pct}%. "
        f"Re-hired personnel tracking stands at {rehire_count} recurring corporate profiles. "
        f"Department distribution: {', '.join([f'{k}: {v}' for k, v in dept_breakdown.items()]) or 'None active'}."
    )

    payload = {
        "status": "success",
        "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        "requested_by": session.get('username'),
        "metrics": {
            "active_headcount": total_active,
            "inactive_archived": total_inactive,
            "total_records_managed": total_all_time,
            "attrition_rate_percentage": attrition_rate_pct,
            "rehire_profiles_count": rehire_count
        },
        "department_distribution": dept_breakdown,
        "ai_llm_ready_prompt": ai_context_prompt
    }
    return jsonify(payload)

# --- Month 2: AI-Powered FAQ Assistant & Knowledge CRUD ---
@app.route('/faq-assistant', methods=['GET'])
@login_required
def faq_assistant():
    conn = get_db_connection()
    faqs = conn.execute('SELECT * FROM faqs ORDER BY id DESC').fetchall()
    conn.close()
    is_admin = session.get('department') in ['HR', 'IT']
    return render_template('faq_assistant.html', faqs=faqs, is_admin=is_admin)

@app.route('/api/v1/faq/ask', methods=['POST'])
@login_required
def ask_faq_ai():
    data = request.get_json() or {}
    user_query = data.get('query', '').strip()
    if not user_query:
        return jsonify({"status": "error", "message": "Please enter a question."}), 400

    vector_dir = app.config.get('VECTOR_DIR', './chroma_faq_db')
    ai_response = query_faq_assistant(user_query, persist_directory=vector_dir)
    return jsonify({"status": "success", **ai_response})

@app.route('/faq/add', methods=['POST'])
@admin_required
def add_faq():
    category = request.form['category'].strip()
    question = request.form['question'].strip()
    answer = request.form['answer'].strip()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('INSERT INTO faqs (category, question, answer, updated_at) VALUES (?, ?, ?, ?)',
                (category, question, answer, now_str))
    new_id = cur.lastrowid
    conn.commit()
    conn.close()

    vector_dir = app.config.get('VECTOR_DIR', './chroma_faq_db')
    sync_faq_to_vector_db(new_id, question, answer, category, persist_directory=vector_dir)
    log_mutation('CREATE_FAQ', new_id, f"Added knowledge entry #{new_id} [{category}]: {question}")
    flash('FAQ entry added and indexed into the AI Vector Store!', 'success')
    return redirect(url_for('faq_assistant'))

@app.route('/faq/edit/<int:id>', methods=['POST'])
@admin_required
def edit_faq(id):
    category = request.form['category'].strip()
    question = request.form['question'].strip()
    answer = request.form['answer'].strip()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db_connection()
    conn.execute('UPDATE faqs SET category = ?, question = ?, answer = ?, updated_at = ? WHERE id = ?',
                 (category, question, answer, now_str, id))
    conn.commit()
    conn.close()

    vector_dir = app.config.get('VECTOR_DIR', './chroma_faq_db')
    sync_faq_to_vector_db(id, question, answer, category, persist_directory=vector_dir)
    log_mutation('UPDATE_FAQ', id, f"Updated knowledge entry #{id} and refreshed vector embedding.")
    flash(f'FAQ #{id} updated and re-indexed in Vector DB.', 'success')
    return redirect(url_for('faq_assistant'))

@app.route('/faq/delete/<int:id>', methods=['POST'])
@admin_required
def delete_faq(id):
    conn = get_db_connection()
    conn.execute('DELETE FROM faqs WHERE id = ?', (id,))
    conn.commit()
    conn.close()

    vector_dir = app.config.get('VECTOR_DIR', './chroma_faq_db')
    delete_faq_from_vector_db(id, persist_directory=vector_dir)
    log_mutation('DELETE_FAQ', id, f"Deleted outdated FAQ #{id} from SQLite and ChromaDB.")
    flash(f'FAQ #{id} deleted and purged from AI Vector Store.', 'info')
    return redirect(url_for('faq_assistant'))

# --- IT Identity & Access Management ---
@app.route('/it/provision', methods=['POST'])
@admin_required
def it_provision_user():
    if session.get('department') != 'IT':
        flash('Access Denied: Only authenticated IT administrators can provision login credentials.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    req_id = request.form.get('req_id')
    employee_id = request.form.get('employee_id') or None
    emp_name = request.form.get('employee_name', '').strip()
    recipient_email = request.form.get('employee_email', '').strip()
    department = request.form['department'].strip()
    role = request.form.get('role', 'Employee')
    raw_username = request.form.get('username', '').strip().lower()
    raw_password = request.form.get('password', '').strip()

    conn = get_db_connection()

    if req_id:
        req_row = conn.execute('SELECT * FROM provisioning_requests WHERE id = ?', (req_id,)).fetchone()
        if req_row:
            employee_id = req_row['employee_id']
            emp_name = emp_name or req_row['employee_name']
            recipient_email = recipient_email or req_row['employee_email']

    if not raw_username:
        first_part = (emp_name.split()[0].lower() if emp_name else 'user')
        first_part = ''.join(ch for ch in first_part if ch.isalnum()) or 'user'
        dept_part = ''.join(ch for ch in department.lower()[:3] if ch.isalnum()) or 'emp'
        base_username = f"{first_part}_{dept_part}"

        username = base_username
        counter = 2
        while conn.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone():
            username = f"{base_username}{counter}"
            counter += 1
    else:
        username = raw_username
        if conn.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone():
            conn.close()
            flash(f"Username '{username}' already exists. Leave blank to auto-generate or choose another.", 'danger')
            return redirect(url_for('department_dashboard', dept_name=session['department']))

    if not raw_password:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789@#!"
        password = ''.join(secrets.choice(alphabet) for _ in range(10))
    else:
        password = raw_password

    pw_hash = generate_password_hash(password)
    cur = conn.cursor()
    cur.execute(
        'INSERT INTO users (username, password_hash, department, role, employee_id, must_change_password, temp_password) VALUES (?, ?, ?, ?, ?, 1, ?)',
        (username, pw_hash, department, role, employee_id, password)
    )
    new_user_id = cur.lastrowid

    if req_id:
        conn.execute("UPDATE provisioning_requests SET status = 'Provisioned' WHERE id = ?", (req_id,))

    conn.commit()
    conn.close()

    email_status = send_credential_email(recipient_email, emp_name, username, password, reason="New Portal Account Provisioned")
    log_mutation('PROVISION_LOGIN', new_user_id, f"IT provisioned '{username}' ({department}) | Email: {email_status}")
    flash(f"✅ Login Created! Username: '{username}' | Temp Password: '{password}' | Email: {email_status}", 'success')
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/it/resend/<int:user_id>', methods=['POST'])
@admin_required
def it_resend_credentials(user_id):
    if session.get('department') != 'IT':
        flash('Access Denied: Only IT administrators can resend credentials.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()

    if not user or not user['temp_password']:
        conn.close()
        flash('User has already set a personal password; temporary credentials are no longer stored.', 'warning')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    recipient_email = ""
    emp_name = user['username']
    if user['employee_id']:
        emp = conn.execute('SELECT name, email FROM employees WHERE id = ?', (user['employee_id'],)).fetchone()
        if emp:
            recipient_email = emp['email']
            emp_name = emp['name']

    conn.close()

    email_status = send_credential_email(
        recipient_email,
        emp_name,
        user['username'],
        user['temp_password'],
        reason="Portal Credentials Reminder"
    )
    log_mutation('RESEND_CREDENTIALS', user_id, f"IT re-shared temp credentials for '{user['username']}' | {email_status}")
    flash(f"📧 Credentials re-shared for '{user['username']}' ({user['temp_password']}) | {email_status}", 'info')
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/it/reissue/<int:user_id>', methods=['POST'])
@admin_required
def it_reissue_temp(user_id):
    if session.get('department') != 'IT':
        flash('Access Denied: Only IT administrators can re-issue credentials.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789@#!"
    new_password = ''.join(secrets.choice(alphabet) for _ in range(10))
    pw_hash = generate_password_hash(new_password)

    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    if user:
        recipient_email = ""
        emp_name = user['username']
        if user['employee_id']:
            emp = conn.execute('SELECT name, email FROM employees WHERE id = ?', (user['employee_id'],)).fetchone()
            if emp:
                recipient_email = emp['email']
                emp_name = emp['name']

        conn.execute(
            'UPDATE users SET password_hash = ?, must_change_password = 1, temp_password = ? WHERE id = ?',
            (pw_hash, new_password, user_id)
        )
        conn.commit()
        email_status = send_credential_email(recipient_email, emp_name, user['username'], new_password, reason="Temporary Password Re-Issued")
        log_mutation('REISSUE_TEMP_PASSWORD', user_id, f"IT re-issued temp password for '{user['username']}' | {email_status}")
        flash(f"✅ Re-issued Temp Password for '{user['username']}': '{new_password}' | Email: {email_status}", 'success')

    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/it/revoke/<int:user_id>', methods=['POST'])
@admin_required
def it_revoke_user(user_id):
    if session.get('department') != 'IT':
        flash('Access Denied: Only IT administrators can revoke login credentials.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    conn = get_db_connection()
    target = conn.execute('SELECT username FROM users WHERE id = ?', (user_id,)).fetchone()
    if target and target['username'] != session['username']:
        conn.execute('DELETE FROM users WHERE id = ?', (user_id,))
        conn.commit()
        log_mutation('REVOKE_LOGIN', user_id, f"IT revoked portal login '{target['username']}'")
        flash(f"Portal login '{target['username']}' has been revoked.", 'info')
    else:
        flash('Cannot revoke your own active IT admin session.', 'danger')
    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/forgot-password', methods=['POST'])
def forgot_password():
    username = request.form['username'].strip().lower()
    note = request.form.get('note', '').strip() or 'User requested password reset from login screen.'
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db_connection()
    user = conn.execute('SELECT id, username, department FROM users WHERE username = ?', (username,)).fetchone()
    if user:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO password_reset_requests (username, note, status, created_at) VALUES (?, ?, 'Pending', ?)",
            (username, note, now_str)
        )
        ticket_id = cur.lastrowid
        conn.execute(
            '''INSERT INTO audit_mutations 
               (action_type, actor_username, actor_department, target_employee_id, details, timestamp) 
               VALUES (?, ?, ?, ?, ?, ?)''',
            ('RAISE_PASSWORD_TICKET', username, user['department'], ticket_id, f"Raised IT password reset ticket #{ticket_id} for '{username}'", now_str)
        )
        conn.commit()
    conn.close()

    flash('If that username exists in our directory, an urgent password reset ticket has been sent to IT Admin.', 'info')
    return redirect(url_for('login'))

@app.route('/it/reset-password/<int:ticket_id>', methods=['POST'])
@admin_required
def it_reset_password(ticket_id):
    if session.get('department') != 'IT':
        flash('Access Denied: Only authenticated IT administrators can reset passwords.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    raw_password = request.form.get('new_password', '').strip()
    if not raw_password:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789@#!"
        new_password = ''.join(secrets.choice(alphabet) for _ in range(10))
    else:
        new_password = raw_password

    conn = get_db_connection()
    ticket = conn.execute('SELECT * FROM password_reset_requests WHERE id = ?', (ticket_id,)).fetchone()

    if ticket:
        user_row = conn.execute('SELECT employee_id FROM users WHERE username = ?', (ticket['username'],)).fetchone()
        recipient_email = ""
        emp_name = ticket['username']
        if user_row and user_row['employee_id']:
            emp_row = conn.execute('SELECT name, email FROM employees WHERE id = ?', (user_row['employee_id'],)).fetchone()
            if emp_row:
                recipient_email = emp_row['email']
                emp_name = emp_row['name']

        pw_hash = generate_password_hash(new_password)
        conn.execute(
            'UPDATE users SET password_hash = ?, must_change_password = 1, temp_password = ? WHERE username = ?',
            (pw_hash, new_password, ticket['username'])
        )
        conn.execute("UPDATE password_reset_requests SET status = 'Resolved' WHERE id = ?", (ticket_id,))
        conn.commit()

        email_status = send_credential_email(recipient_email, emp_name, ticket['username'], new_password, reason="Password Reset Completed")
        log_mutation('IT_RESET_PASSWORD', ticket_id, f"IT reset password for '{ticket['username']}' (Ticket #{ticket_id}) | {email_status}")
        flash(f"✅ New Temp Password for '{ticket['username']}': '{new_password}' (Must change on next login) | Email: {email_status}", 'success')

    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

# --- Phase 3: Smart Task Manager CRUD + AI Task Parser + AI Auto-Router + AI Coach ---
@app.route('/tasks/add', methods=['POST'])
@login_required
def add_task():
    is_admin = session.get('department') in ['HR', 'IT']
    title = request.form['title'].strip()
    description = request.form.get('description', '').strip()
    priority = request.form.get('priority', 'Medium').strip()
    due_date = request.form['due_date'].strip()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    if is_admin:
        assigned_to = request.form['assigned_to'].strip()
        department = request.form['department'].strip()
    else:
        assigned_to = request.form.get('assigned_to', session['username']).strip() or session['username']
        department = session['department']

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('''
        INSERT INTO tasks (title, description, assigned_to, department, priority, due_date, status, created_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?)
    ''', (title, description, assigned_to, department, priority, due_date, session['username'], now_str))
    task_id = cur.lastrowid
    conn.commit()
    conn.close()

    log_mutation('CREATE_TASK', task_id, f"Created [{priority}] task '{title}' for {assigned_to} ({department}, due {due_date})")
    flash(f"Task '{title}' created and assigned to {assigned_to}!", 'success')
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/tasks/edit/<int:task_id>', methods=['GET', 'POST'])
@login_required
def edit_task(task_id):
    conn = get_db_connection()
    task = conn.execute('SELECT * FROM tasks WHERE id = ?', (task_id,)).fetchone()
    is_admin = session.get('department') in ['HR', 'IT']

    if not task:
        conn.close()
        flash('Task not found.', 'warning')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    if not is_admin and task['assigned_to'] != session['username'] and task['created_by'] != session['username']:
        conn.close()
        flash('Access Denied: You can only edit tasks assigned to or created by you.', 'danger')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    if request.method == 'POST':
        title = request.form['title'].strip()
        description = request.form.get('description', '').strip()
        priority = request.form['priority'].strip()
        due_date = request.form['due_date'].strip()
        status = request.form['status'].strip()
        assigned_to = request.form['assigned_to'].strip() if is_admin else task['assigned_to']
        department = request.form['department'].strip() if is_admin else task['department']

        conn.execute('''
            UPDATE tasks
            SET title = ?, description = ?, assigned_to = ?, department = ?, priority = ?, due_date = ?, status = ?
            WHERE id = ?
        ''', (title, description, assigned_to, department, priority, due_date, status, task_id))
        conn.commit()
        conn.close()

        log_mutation('UPDATE_TASK', task_id, f"Updated task #{task_id} ('{title}' -> {priority}, {status}, due {due_date})")
        flash(f"Task '{title}' updated successfully.", 'success')
        return redirect(url_for('department_dashboard', dept_name=session['department']))

    assignable_users = conn.execute('SELECT username, department FROM users ORDER BY username ASC').fetchall()
    conn.close()
    return render_template('edit_task.html', task=task, is_admin=is_admin, assignable_users=assignable_users)

@app.route('/tasks/status/<int:task_id>', methods=['POST'])
@login_required
def update_task_status(task_id):
    new_status = request.form['status'].strip()
    is_admin = session.get('department') in ['HR', 'IT']
    conn = get_db_connection()
    task = conn.execute('SELECT * FROM tasks WHERE id = ?', (task_id,)).fetchone()

    if task:
        if not is_admin and task['assigned_to'] != session['username'] and task['created_by'] != session['username']:
            conn.close()
            flash('Access Denied: You can only update status on your own tasks.', 'danger')
            return redirect(url_for('department_dashboard', dept_name=session['department']))

        conn.execute('UPDATE tasks SET status = ? WHERE id = ?', (new_status, task_id))
        conn.commit()
        log_mutation('UPDATE_TASK_STATUS', task_id, f"Marked task #{task_id} ('{task['title']}') as {new_status}")
        flash(f"Task '{task['title']}' updated to {new_status}.", 'info')

    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/tasks/delete/<int:task_id>', methods=['POST'])
@login_required
def delete_task(task_id):
    is_admin = session.get('department') in ['HR', 'IT']
    conn = get_db_connection()
    task = conn.execute('SELECT * FROM tasks WHERE id = ?', (task_id,)).fetchone()

    if task:
        if not is_admin and task['created_by'] != session['username']:
            conn.close()
            flash('Access Denied: Only Admins or the task creator can delete this task.', 'danger')
            return redirect(url_for('department_dashboard', dept_name=session['department']))

        conn.execute('DELETE FROM tasks WHERE id = ?', (task_id,))
        conn.commit()
        log_mutation('DELETE_TASK', task_id, f"Deleted task #{task_id} ('{task['title']}')")
        flash(f"Task '{task['title']}' removed.", 'info')

    conn.close()
    return redirect(url_for('department_dashboard', dept_name=session['department']))

@app.route('/api/v1/tasks/ai-parse', methods=['POST'])
@login_required
def ai_parse_task():
    """
    Natural-Language Task Quick-Add Parser.
    Extracts title, assigned_to, department, priority, and due_date from plain English.
    """
    data = request.get_json() or {}
    prompt_text = data.get('text', '').strip()
    if not prompt_text:
        return jsonify({"status": "error", "message": "Enter a task instruction first."}), 400

    conn = get_db_connection()
    users = conn.execute('SELECT username, department FROM users').fetchall()
    conn.close()
    user_map = {u['username'].lower(): {"username": u['username'], "department": u['department']} for u in users}

    today = datetime.now()
    default_due = (today + timedelta(days=2)).strftime('%Y-%m-%d')

    # Try Gemini JSON extraction first if API key is configured
    api_key = os.environ.get('GEMINI_API_KEY', '').strip()
    if api_key and genai is not None:
        try:
            client = genai.Client(api_key=api_key)
            sys_prompt = (
                f"Today's date is {today.strftime('%Y-%m-%d')}. Available portal users: {list(user_map.values())}. "
                f"Extract a JSON object from this task request with exact keys: "
                f"title (string), description (string), assigned_to (matching username or ''), "
                f"department (string), priority ('High'|'Medium'|'Low'), due_date ('YYYY-MM-DD'). "
                f"Return ONLY raw JSON without markdown fences.\nRequest: {prompt_text}"
            )
            resp = client.models.generate_content(model="gemini-2.5-flash", contents=sys_prompt)
            raw_json = re.sub(r'^```json|```$', '', (resp.text or '').strip()).strip()
            parsed = json.loads(raw_json)
            return jsonify({"status": "success", "mode": "gemini-nlp", "task": parsed})
        except Exception as e:
            print(f"[AI TASK PARSER FALLBACK] {e}")

    # Deterministic NLP Fallback (works 100% offline)
    lower_text = prompt_text.lower()
    priority = 'Medium'
    if any(k in lower_text for k in ['high', 'urgent', 'asap', 'critical']):
        priority = 'High'
    elif any(k in lower_text for k in ['low', 'minor', 'whenever']):
        priority = 'Low'

    due_date = default_due
    if 'today' in lower_text:
        due_date = today.strftime('%Y-%m-%d')
    elif 'tomorrow' in lower_text:
        due_date = (today + timedelta(days=1)).strftime('%Y-%m-%d')
    elif 'next week' in lower_text:
        due_date = (today + timedelta(days=7)).strftime('%Y-%m-%d')
    else:
        date_match = re.search(r'(\d{4}-\d{2}-\d{2})', prompt_text)
        if date_match:
            due_date = date_match.group(1)

    matched_user = ""
    matched_dept = session.get('department', 'Engineering')
    for uname_lower, info in user_map.items():
        if uname_lower in lower_text:
            matched_user = info['username']
            matched_dept = info['department']
            break

    clean_title = re.sub(r'^(assign|create|add|task)\s+', '', prompt_text, flags=re.IGNORECASE).strip()
    return jsonify({
        "status": "success",
        "mode": "rule-nlp",
        "task": {
            "title": clean_title[:80],
            "description": f"AI Quick-Add from: '{prompt_text}'",
            "assigned_to": matched_user,
            "department": matched_dept,
            "priority": priority,
            "due_date": due_date
        }
    })

@app.route('/api/v1/tasks/ai-recommend-assignee', methods=['POST'])
@admin_required
def ai_recommend_assignee():
    """
    Smart Task Auto-Router: combines ChromaDB semantic role matching + live workload balancing.
    """
    data = request.get_json() or {}
    task_text = f"{data.get('title', '')} {data.get('description', '')}".strip()
    if not task_text:
        return jsonify({"status": "error", "message": "Enter a task title first so AI can match the best assignee."}), 400

    conn = get_db_connection()
    rows = conn.execute('''
        SELECT u.username, u.department, COALESCE(e.role, u.role) AS role_title,
               (SELECT COUNT(*) FROM tasks t WHERE t.assigned_to = u.username AND t.status != 'Completed') AS active_tasks
        FROM users u
        LEFT JOIN employees e ON u.employee_id = e.id
    ''').fetchall()
    conn.close()

    candidates = [dict(r) for r in rows]
    best = rank_best_assignee(task_text, candidates)
    if not best:
        return jsonify({"status": "error", "message": "No active users available."}), 404

    return jsonify({
        "status": "success",
        "recommended": best,
        "reason": f"Best fit: {best['username']} ({best['department']} — {best['role_title']}) | Semantic Role Match: {best['semantic_match']}% | Current Active Queue: {best['active_tasks']} task(s)"
    })

@app.route('/api/v1/tasks/ai-coach', methods=['GET'])
@login_required
def ai_task_coach():
    conn = get_db_connection()
    is_admin = session.get('department') in ['HR', 'IT']
    today_str = datetime.now().strftime('%Y-%m-%d')

    if is_admin:
        rows = conn.execute('SELECT * FROM tasks').fetchall()
    else:
        rows = conn.execute(
            'SELECT * FROM tasks WHERE department = ? OR assigned_to = ?',
            (session['department'], session['username'])
        ).fetchall()
    conn.close()

    total = len(rows)
    if total == 0:
        return jsonify({
            "status": "success",
            "summary": "Your task board is currently clear.",
            "recommendations": [
                "Create 2-3 concrete sprint milestones with clear due dates so the AI Coach can prioritize your daily focus queue."
            ],
            "next_best_action": "Add your top priority task above to start tracking velocity."
        })

    completed = [r for r in rows if r['status'] == 'Completed']
    active = [r for r in rows if r['status'] != 'Completed']
    overdue = [r for r in active if r['due_date'] < today_str]
    due_today = [r for r in active if r['due_date'] == today_str]
    high_pri = [r for r in active if r['priority'] == 'High']
    in_progress = [r for r in active if r['status'] == 'In Progress']

    completion_rate = round((len(completed) / total) * 100)

    load_map = {}
    for r in active:
        load_map[r['assigned_to']] = load_map.get(r['assigned_to'], 0) + 1
    overloaded = [f"{user} ({cnt} active)" for user, cnt in load_map.items() if cnt >= 3]

    def urgency_score(t):
        score = 0
        if t['due_date'] < today_str:
            score += 100
        elif t['due_date'] == today_str:
            score += 60
        if t['priority'] == 'High':
            score += 40
        elif t['priority'] == 'Medium':
            score += 20
        if t['status'] == 'In Progress':
            score += 10
        return score

    ranked_active = sorted(active, key=urgency_score, reverse=True)
    top_task = ranked_active[0] if ranked_active else None

    recommendations = []
    if overdue:
        names = ", ".join([f"'{t['title']}' ({t['assigned_to']})" for t in overdue[:3]])
        recommendations.append(f"🚨 Overdue Escalation: {len(overdue)} task(s) past due ({names}). Resolve or renegotiate deadlines before starting new Low-priority work.")
    if len(in_progress) > 2:
        recommendations.append(f"⚡ Context-Switching Alert: {len(in_progress)} tasks are simultaneously 'In Progress'. Cap WIP (Work-In-Progress) to 2 tasks to finish faster.")
    if high_pri:
        recommendations.append(f"🎯 Deep-Work Block: Schedule a 90-minute uninterrupted morning block for your {len(high_pri)} High-priority task(s).")
    if overloaded and is_admin:
        recommendations.append(f"⚖️ Workload Rebalancing: {', '.join(overloaded)} carry heavy active queues—consider reassigning Medium/Low tasks.")
    if not recommendations:
        recommendations.append("✅ Healthy Pace: No overdue bottlenecks detected. Batch similar Pending tasks together this afternoon.")

    next_action = (
        f"Tackle '{top_task['title']}' (Assigned to {top_task['assigned_to']}, Priority: {top_task['priority']}, Due: {top_task['due_date']})"
        if top_task else "All assigned tasks are completed—great work!"
    )

    return jsonify({
        "status": "success",
        "summary": f"Completion Velocity: {completion_rate}% ({len(completed)}/{total} done) | Active: {len(active)} | Overdue: {len(overdue)} | Due Today: {len(due_today)}",
        "next_best_action": next_action,
        "recommendations": recommendations
    })

if __name__ == '__main__':
    app.run(debug=True)