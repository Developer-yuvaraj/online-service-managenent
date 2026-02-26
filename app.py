from flask import Flask, render_template, request, redirect, url_for, session, flash, send_from_directory
import sqlite3
from functools import wraps
import os
import bcrypt
import uuid
import hashlib
from datetime import datetime, timedelta  # ← Add timedelta here
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = 'your_secret_key_here_change_in_production'

# ========== ADD THESE SESSION CONFIGURATION LINES ==========
app.config['SESSION_PERMANENT'] = True
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)  # Session lasts 7 days
app.config['SESSION_COOKIE_SECURE'] = False  # Set True if using HTTPS
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# ===========================================================

app.config['UPLOAD_FOLDER'] = os.path.join('static', 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'pdf'}

# Admin commission (keep as configured)
ADMIN_COMMISSION_PERCENT = 10  # Admin takes 10% commission

# -------------------------
# Helper: allowed file
# -------------------------
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# ======================
# File Upload Function
# ======================
def save_uploaded_file(file, folder='uploads'):
    """
    Save uploaded file to static folder using secure filename and a uuid prefix.
    Returns the relative filename stored inside app.config['UPLOAD_FOLDER'] subfolder.
    """
    if file and file.filename:
        if not allowed_file(file.filename):
            return None

        # Create upload folder if not exists
        upload_path = os.path.join(app.config['UPLOAD_FOLDER'], folder)
        os.makedirs(upload_path, exist_ok=True)

        # Sanitize filename
        raw_name = secure_filename(file.filename)
        _, ext = os.path.splitext(raw_name)

        # Generate unique filename
        filename = f"{uuid.uuid4().hex}{ext}"

        # Save file
        full_path = os.path.join(upload_path, filename)
        file.save(full_path)

        # Return path relative to upload folder root (use forward slashes in DB)
        return f"{folder}/{filename}".replace(os.sep, '/')
    return None

# ==================== FILE SERVING ROUTE ====================
@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    """Serve uploaded files from the configured upload folder (safe)."""
    # Prevent directory traversal
    if '..' in filename or filename.startswith('/'):
        return "Invalid filename", 403

    upload_root = app.config['UPLOAD_FOLDER']
    # Normalize path separators
    safe_filename = filename.replace('\\', '/')
    # send_from_directory will handle header/content-type etc.
    return send_from_directory(upload_root, safe_filename)

# Database helper
def get_db():
    conn = sqlite3.connect('database.db')
    conn.row_factory = sqlite3.Row
    return conn

# Database initialization
def init_db():
    conn = sqlite3.connect('database.db')
    c = conn.cursor()

    # Users table
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        phone TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    # Service providers table
    c.execute('''CREATE TABLE IF NOT EXISTS service_providers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        phone TEXT NOT NULL,
        address TEXT NOT NULL,
        experience TEXT NOT NULL,
        service_type TEXT NOT NULL,
        photo_path TEXT,
        aadhaar_path TEXT,
        status TEXT DEFAULT 'pending',
        hourly_rate REAL DEFAULT 0,
        daily_rate REAL DEFAULT 0,
        rating REAL DEFAULT 0,
        is_banned INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    # Bookings table
    c.execute('''CREATE TABLE IF NOT EXISTS bookings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        provider_id INTEGER NOT NULL,
        service_type TEXT NOT NULL,
        description TEXT NOT NULL,
        location TEXT NOT NULL,
        booking_date DATE NOT NULL,
        booking_time TIME,
        status TEXT DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id),
        FOREIGN KEY (provider_id) REFERENCES service_providers(id)
    )''')

    # Reviews table
    c.execute('''CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        booking_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        provider_id INTEGER NOT NULL,
        rating INTEGER NOT NULL,
        comment TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (booking_id) REFERENCES bookings(id),
        FOREIGN KEY (user_id) REFERENCES users(id),
        FOREIGN KEY (provider_id) REFERENCES service_providers(id)
    )''')

    # Transactions table (single authoritative definition)
    # NOTE: default status is 'pending' so new user payments are treated as awaiting payout
    c.execute('''CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        booking_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        provider_id INTEGER NOT NULL,
        amount REAL NOT NULL,
        admin_amount REAL NOT NULL,
        provider_amount REAL NOT NULL,
        transaction_type TEXT DEFAULT 'payment_to_admin',
        payment_method TEXT,
        payment_proof_path TEXT,
        status TEXT DEFAULT 'pending',  -- 'pending' = admin holding, 'paid_to_provider' = provider paid
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (booking_id) REFERENCES bookings(id)
    )''')

    # ALTER bookings for payment fields (safe - ignores if exists)
    try:
        c.execute("ALTER TABLE bookings ADD COLUMN payment_status TEXT DEFAULT 'pending'")
        c.execute("ALTER TABLE bookings ADD COLUMN amount REAL DEFAULT 0")
        c.execute("ALTER TABLE bookings ADD COLUMN admin_commission REAL DEFAULT 0")
        c.execute("ALTER TABLE bookings ADD COLUMN provider_amount REAL DEFAULT 0")
        c.execute("ALTER TABLE bookings ADD COLUMN payment_method TEXT")
        c.execute("ALTER TABLE bookings ADD COLUMN payment_proof_path TEXT")
    except sqlite3.OperationalError:
        pass  # Columns already exist

    # Demo provider
    c.execute("INSERT OR IGNORE INTO service_providers (id, name, status, service_type, hourly_rate) VALUES (1, 'Test Electrician', 'approved', 'Electrician', 500)")
    # Demo admin user
    try:
        c.execute("INSERT INTO users (name, email, password, phone) VALUES (?, ?, ?, ?)",
                  ('Admin', 'admin@test.com', 'admin123', '0000000000'))
    except sqlite3.IntegrityError:
        pass

    conn.commit()
    conn.close()

# -------------------------
# Routes (kept original order as much as possible)
# -------------------------
@app.route('/')
def landing():
    return render_template('landing.html')

# ==================== USER AUTH / REGISTRATION ====================
# ==================== USER AUTH / REGISTRATION ====================
@app.route('/user', methods=['GET', 'POST'])
def user_auth():
    conn = get_db()
    action = 'login'

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'login':
            email = request.form.get('email')
            password = request.form.get('password')

            user = conn.execute('SELECT * FROM users WHERE email = ?', (email,)).fetchone()

            if user:
                # Check password (handle bcrypt and old formats)
                if user['password'].startswith('$2'):
                    # bcrypt
                    if bcrypt.checkpw(password.encode('utf-8'), user['password'].encode('utf-8')):
                        # ===== MAKE SESSION PERMANENT =====
                        session.permanent = True
                        session.modified = True
                        # ==================================
                        
                        session['user_id'] = user['id']
                        session['user_name'] = user['name']
                        session['user_email'] = user['email']
                        session['user_type'] = 'user'
                        conn.close()
                        flash('Login successful!', 'success')
                        return redirect(url_for('user_dashboard'))
                    else:
                        flash('Invalid password!', 'error')
                        
                elif hashlib.sha256(password.encode()).hexdigest() == user['password']:
                    # SHA256 - migrate to bcrypt
                    new_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
                    conn.execute('UPDATE users SET password = ? WHERE id = ?', (new_hash, user['id']))
                    conn.commit()
                    
                    # ===== MAKE SESSION PERMANENT =====
                    session.permanent = True
                    session.modified = True
                    # ==================================
                    
                    session['user_id'] = user['id']
                    session['user_name'] = user['name']
                    session['user_email'] = user['email']
                    session['user_type'] = 'user'
                    conn.close()
                    flash('Login successful!', 'success')
                    return redirect(url_for('user_dashboard'))
                    
                elif user['password'] == password:
                    # Plain text - migrate to bcrypt
                    new_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
                    conn.execute('UPDATE users SET password = ? WHERE id = ?', (new_hash, user['id']))
                    conn.commit()
                    
                    # ===== MAKE SESSION PERMANENT =====
                    session.permanent = True
                    session.modified = True
                    # ==================================
                    
                    session['user_id'] = user['id']
                    session['user_name'] = user['name']
                    session['user_email'] = user['email']
                    session['user_type'] = 'user'
                    conn.close()
                    flash('Login successful!', 'success')
                    return redirect(url_for('user_dashboard'))
                else:
                    flash('Invalid password!', 'error')
            else:
                flash('Email not registered!', 'error')

        elif action == 'register':
            name = request.form.get('name')
            email = request.form.get('email')
            phone = request.form.get('phone')
            password = request.form.get('password')

            # Check if email already exists
            existing = conn.execute('SELECT id FROM users WHERE email = ?', (email,)).fetchone()
            if existing:
                flash('Email already registered!', 'error')
            else:
                # Hash password with bcrypt
                hashed_password = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

                conn.execute('INSERT INTO users (name, email, password, phone) VALUES (?, ?, ?, ?)',
                           (name, email, hashed_password, phone))
                conn.commit()
                conn.close()

                flash('Registration successful! Please login.', 'success')
                return redirect(url_for('user_auth'))

    # ===== CRITICAL FIX: Always return template at the end =====
    conn.close()
    return render_template('user_auth.html', action=action)
# User dashboard (consolidated)
@app.route('/user/home')
def user_dashboard():
    if 'user_id' not in session or session.get('user_type') != 'user':
        flash('Please login first!', 'error')
        return redirect(url_for('user_auth'))

    conn = get_db()
    user_id = session['user_id']

    # Get user details
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()

    # Get all approved service providers
    providers = conn.execute('''
        SELECT sp.*, 
               (SELECT COUNT(*) FROM bookings WHERE provider_id = sp.id AND status = 'completed') as total_bookings
        FROM service_providers sp
        WHERE sp.status = 'approved'
    ''').fetchall()

    # Get user's bookings
    bookings = conn.execute('''
        SELECT b.*, sp.name as provider_name, sp.service_type, sp.phone as provider_phone
        FROM bookings b
        JOIN service_providers sp ON b.provider_id = sp.id
        WHERE b.user_id = ?
        ORDER BY b.id DESC
    ''', (user_id,)).fetchall()

    conn.close()

    # ADD THIS LINE - Define service types for the template
    services = ['Plumber', 'Electrician', 'AC Mechanic', 'Worker']

    # UPDATE THIS LINE - Pass services variable
    return render_template('user_home.html', user=user, providers=providers, bookings=bookings, services=services)
@app.route('/service-providers/<service_type>')
def service_providers(service_type):
    if 'user_id' not in session:
        flash('Please login first!', 'error')
        return redirect(url_for('user_auth'))

    normalized_name = service_type.replace('-', ' ').title()

    conn = get_db()
    providers = conn.execute('''
        SELECT *, 0 as avg_rating 
        FROM service_providers 
        WHERE service_type = ? 
        AND status = 'approved' 
        AND is_banned = 0
    ''', (normalized_name,)).fetchall()
    conn.close()

    return render_template('service_providers.html',
                         service_type=normalized_name,
                         providers=providers)

@app.route('/user/book/<int:provider_id>', methods=['GET', 'POST'])
def booking_form(provider_id):
    if 'user_id' not in session or session.get('user_type') != 'user':
        return redirect(url_for('user_auth'))

    conn = get_db()
    provider = conn.execute('SELECT * FROM service_providers WHERE id = ?', (provider_id,)).fetchone()

    if request.method == 'POST':
        description = request.form.get('description')
        location = request.form.get('location')
        booking_date = request.form.get('booking_date')
        booking_time = request.form.get('booking_time')

        conn.execute('''INSERT INTO bookings 
                       (user_id, provider_id, service_type, description, location, booking_date, booking_time)
                       VALUES (?, ?, ?, ?, ?, ?, ?)''',
                    (session['user_id'], provider_id, provider['service_type'],
                     description, location, booking_date, booking_time))
        conn.commit()
        conn.close()

        flash('Booking submitted successfully!', 'success')
        return redirect(url_for('my_bookings'))

    conn.close()
    return render_template('booking_form.html', provider=provider, now=datetime.now())

@app.route('/user/bookings')
def my_bookings():
    if 'user_id' not in session or session.get('user_type') != 'user':
        return redirect(url_for('user_auth'))

    conn = get_db()
    bookings = conn.execute('''
        SELECT b.*, sp.name as provider_name, sp.phone as provider_phone,
               r.rating as review_rating, r.comment as review_comment
        FROM bookings b
        JOIN service_providers sp ON b.provider_id = sp.id
        LEFT JOIN reviews r ON b.id = r.booking_id
        WHERE b.user_id = ?
        ORDER BY b.created_at DESC
    ''', (session['user_id'],)).fetchall()
    conn.close()

    return render_template('my_bookings.html', bookings=bookings)

@app.route('/user/review/<int:booking_id>', methods=['POST'])
def submit_review(booking_id):
    if 'user_id' not in session or session.get('user_type') != 'user':
        return redirect(url_for('user_auth'))

    rating = request.form.get('rating')
    comment = request.form.get('comment')

    conn = get_db()
    booking = conn.execute('SELECT * FROM bookings WHERE id = ?', (booking_id,)).fetchone()

    conn.execute('''INSERT INTO reviews (booking_id, user_id, provider_id, rating, comment)
                   VALUES (?, ?, ?, ?, ?)''',
                (booking_id, session['user_id'], booking['provider_id'], rating, comment))
    conn.commit()
    conn.close()

    flash('Review submitted successfully!', 'success')
    return redirect(url_for('my_bookings'))

# ==================== PROVIDER ROUTES ====================
# ==================== PROVIDER ROUTES ====================
@app.route('/provider', methods=['GET', 'POST'])
def provider_auth():
    conn = get_db()
    action = 'login'

    def migrate_password_to_bcrypt(provider_id, input_password, provider_password):
        """
        If old password matches, update to bcrypt format
        """
        import hashlib

        # Check if already bcrypt
        if provider_password.startswith('$2'):
            return True

        # Check plain text
        if provider_password == input_password:
            new_hash = bcrypt.hashpw(input_password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
            conn.execute('UPDATE service_providers SET password = ? WHERE id = ?', (new_hash, provider_id))
            conn.commit()
            return True

        # Check SHA256
        if hashlib.sha256(input_password.encode()).hexdigest() == provider_password:
            new_hash = bcrypt.hashpw(input_password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
            conn.execute('UPDATE service_providers SET password = ? WHERE id = ?', (new_hash, provider_id))
            conn.commit()
            return True

        return False

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'login':
            email = request.form.get('email')
            password = request.form.get('password')

            provider = conn.execute('SELECT * FROM service_providers WHERE email = ?', (email,)).fetchone()

            if provider:
                # Check if verified and not banned
                if provider['status'] != 'approved':
                    if provider['status'] == 'pending':
                        flash('Your account is pending approval!', 'error')
                    elif provider['status'] == 'rejected':
                        flash('Your application was rejected!', 'error')
                    elif provider['is_banned'] == 1:
                        flash('Your account has been banned!', 'error')
                # Check password - with migration support
                elif migrate_password_to_bcrypt(provider['id'], password, provider['password']):
                    # ========== ADD THESE LINES (CRITICAL FIX) ==========
                    session.permanent = True      # Make session permanent
                    session.modified = True       # Force session save
                    # ====================================================
                    
                    session['provider_id'] = provider['id']
                    session['provider_name'] = provider['name']
                    session['user_type'] = 'provider'
                    conn.close()
                    
                    flash('Login successful!', 'success')
                    return redirect(url_for('provider_dashboard'))
                else:
                    flash('Invalid password!', 'error')
            else:
                flash('Email not registered!', 'error')

        elif action == 'register':
            name = request.form.get('name')
            email = request.form.get('email')
            phone = request.form.get('phone')
            password = request.form.get('password')
            address = request.form.get('address')
            experience = request.form.get('experience')
            service_type = request.form.get('service_type')

            # Check if email already exists
            existing = conn.execute('SELECT id FROM service_providers WHERE email = ?', (email,)).fetchone()
            if existing:
                flash('Email already registered!', 'error')
            else:
                # Handle file uploads
                photo_filename = None
                aadhaar_filename = None

                if 'photo' in request.files:
                    photo = request.files['photo']
                    if photo.filename:
                        photo_filename = save_uploaded_file(photo, 'photos')

                if 'aadhaar' in request.files:
                    aadhaar = request.files['aadhaar']
                    if aadhaar.filename:
                        aadhaar_filename = save_uploaded_file(aadhaar, 'documents')

                # Hash password with bcrypt (NEW FORMAT)
                hashed_password = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

                conn.execute('''
                    INSERT INTO service_providers (name, email, password, phone, address, experience, service_type, photo_path, aadhaar_path)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (name, email, hashed_password, phone, address, experience, service_type, photo_filename, aadhaar_filename))

                conn.commit()
                conn.close()

                flash('Registration successful! Wait for admin approval.', 'success')
                return redirect(url_for('provider_auth'))

    conn.close()
    return render_template('provider_auth.html', action=action)
@app.route('/provider/dashboard')
def provider_dashboard():
    if 'provider_id' not in session or session.get('user_type') != 'provider':
        return redirect(url_for('provider_auth'))

    conn = get_db()
    provider_id = session['provider_id']

    provider = conn.execute('SELECT * FROM service_providers WHERE id = ?', (provider_id,)).fetchone()

    # Bookings
    bookings = conn.execute('''
        SELECT b.*, u.name as user_name, u.phone as user_phone
        FROM bookings b JOIN users u ON b.user_id = u.id
        WHERE b.provider_id = ?
        ORDER BY b.created_at DESC
    ''', (provider_id,)).fetchall()

    # Reviews
    reviews = conn.execute('''
        SELECT r.*, u.name as user_name
        FROM reviews r JOIN users u ON r.user_id = u.id
        WHERE r.provider_id = ?
        ORDER BY r.created_at DESC
    ''', (provider_id,)).fetchall()

    # Earnings Stats
    total_earned = conn.execute('''
        SELECT COALESCE(SUM(provider_amount), 0) FROM transactions 
        WHERE provider_id = ? AND status = 'paid_to_provider'
    ''', (provider_id,)).fetchone()[0]

    pending_earnings = conn.execute('''
        SELECT COALESCE(SUM(provider_amount), 0) FROM transactions 
        WHERE provider_id = ? AND status = 'pending'
    ''', (provider_id,)).fetchone()[0]

    completed_bookings = conn.execute('''
        SELECT COUNT(*) FROM bookings WHERE provider_id = ? AND status = 'completed'
    ''', (provider_id,)).fetchone()[0]

    conn.close()

    return render_template('provider_dashboard.html',
                          provider=provider,
                          bookings=bookings,
                          reviews=reviews,
                          total_earned=total_earned,
                          pending_earnings=pending_earnings,
                          completed_bookings=completed_bookings)

@app.route('/provider/status')
def provider_status():
    if 'provider_id' not in session:
        return redirect(url_for('provider_auth'))

    conn = get_db()
    provider = conn.execute('SELECT * FROM service_providers WHERE id = ?', (session['provider_id'],)).fetchone()
    conn.close()

    provider_dict = dict(provider) if provider else None

    return render_template('provider_status.html', provider=provider_dict)

# Provider: rate booking
@app.route('/booking/rate/<int:booking_id>/<int:rating>')
def rate_booking(booking_id, rating):
    if 'user_id' not in session or session.get('user_type') != 'user':
        flash('Please login first!', 'error')
        return redirect(url_for('user_auth'))

    rating = max(1, min(5, rating))  # clamp to 1–5
    conn = get_db()
    conn.execute("""
        UPDATE bookings
        SET rating = ?
        WHERE id = ? AND user_id = ?
    """, (rating, booking_id, session['user_id']))
    conn.commit()
    conn.close()

    flash('Thanks for rating!', 'success')
    return redirect(url_for('user_dashboard'))

# Provider: update booking status
@app.route('/provider/booking/<int:booking_id>/<action>')
def update_booking_status(booking_id, action):
    if 'provider_id' not in session or session.get('user_type') != 'provider':
        flash('Access denied!', 'error')
        return redirect(url_for('provider_auth'))

    valid_actions = ['approved', 'rejected', 'completed']
    if action not in valid_actions:
        flash('Invalid action!', 'error')
        return redirect(url_for('provider_dashboard'))

    conn = get_db()
    booking = conn.execute('SELECT * FROM bookings WHERE id = ? AND provider_id = ?', 
                          (booking_id, session['provider_id'])).fetchone()

    if booking:
        old_status = booking['status']
        conn.execute('UPDATE bookings SET status = ? WHERE id = ?', (action, booking_id))
        conn.commit()
        flash(f'Booking changed from "{old_status}" to "{action}"!', 'success')

    conn.close()
    return redirect(url_for('provider_dashboard'))

# Rate provider (from service page)
@app.route('/rate_provider/<int:provider_id>', methods=['POST'])
def rate_provider(provider_id):
    if 'user_id' not in session:
        return redirect(url_for('user_auth'))

    rating_value = int(request.form.get('rating'))
    service_type = request.form.get('service_type_hidden')  # To redirect back correctly

    try:
        conn = sqlite3.connect('database.db')
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT id, rating_count, rating_sum FROM service_providers WHERE id = ?", (provider_id,))
        provider = cursor.fetchone()

        if provider:
            current_count = provider['rating_count'] if provider['rating_count'] else 0
            current_sum = provider['rating_sum'] if provider['rating_sum'] else 0

            new_count = current_count + 1
            new_sum = current_sum + rating_value
            new_avg = round(new_sum / new_count, 1) if new_count > 0 else 0

            cursor.execute("""
                UPDATE service_providers 
                SET rating_count = ?, rating_sum = ?, avg_rating = ? 
                WHERE id = ?
            """, (new_count, new_sum, new_avg, provider_id))

            conn.commit()

    except Exception as e:
        print(f"Database Error: {e}")
    finally:
        if conn:
            conn.close()

    return redirect(url_for('service_providers', service_type=service_type))

# ==================== DEBUG ROUTE ====================
@app.route('/debug/files')
def debug_files():
    """Debug route to check uploaded files and database paths"""
    if not session.get('admin'):
        return "Access denied - Admin only", 403

    debug_info = ['<html><head><style>body{font-family:Arial;padding:20px;} h2{color:#333;border-bottom:2px solid #007bff;padding-bottom:10px;} .success{color:green;} .error{color:red;}</style></head><body>']
    debug_info.append('<h1>🔍 File Upload Debug Information</h1>')

    upload_folder = app.config['UPLOAD_FOLDER']

    if os.path.exists(upload_folder):
        debug_info.append(f"<p class='success'>✅ Upload folder exists: {upload_folder}</p>")
        for root, dirs, files in os.walk(upload_folder):
            debug_info.append(f"<p><strong>{root}/</strong></p>")
            for file in files:
                full_path = os.path.join(root, file)
                size_kb = os.path.getsize(full_path) / 1024
                debug_info.append(f"<p style='margin-left:20px'>📄 {file} ({size_kb:.2f} KB)</p>")
    else:
        debug_info.append(f"<p class='error'>❌ Upload folder missing: {upload_folder}</p>")

    conn = get_db()
    providers = conn.execute('SELECT id, name, email, photo_path, aadhaar_path FROM service_providers').fetchall()
    conn.close()

    if len(providers) == 0:
        debug_info.append("<p>No providers in database yet.</p>")

    for provider in providers:
        debug_info.append(f"<div style='background:#f5f5f5;padding:15px;margin:10px 0;border-radius:5px;'>")
        debug_info.append(f"<p><strong>Provider #{provider['id']}: {provider['name']}</strong></p>")
        debug_info.append(f"<p>📧 Email: {provider['email']}</p>")

        if provider['photo_path']:
            debug_info.append(f"<p>📷 Photo DB Path: <code>{provider['photo_path']}</code></p>")
            photo_full_path = os.path.join(upload_folder, provider['photo_path'].replace('/', os.sep))
            photo_exists = os.path.exists(photo_full_path)
            debug_info.append(f"<p>📷 Photo Full Path: <code>{photo_full_path}</code></p>")
            if photo_exists:
                debug_info.append(f"<p class='success'>✅ Photo file exists</p>")
                debug_info.append(f"<p><a href='/uploads/{provider['photo_path']}' target='_blank'>View Photo</a></p>")
            else:
                debug_info.append(f"<p class='error'>❌ Photo file NOT found</p>")
        else:
            debug_info.append("<p>📷 No photo uploaded</p>")

        if provider['aadhaar_path']:
            debug_info.append(f"<p>📄 Aadhaar DB Path: <code>{provider['aadhaar_path']}</code></p>")
            aadhaar_full_path = os.path.join(upload_folder, provider['aadhaar_path'].replace('/', os.sep))
            aadhaar_exists = os.path.exists(aadhaar_full_path)
            debug_info.append(f"<p>📄 Aadhaar Full Path: <code>{aadhaar_full_path}</code></p>")
            if aadhaar_exists:
                debug_info.append(f"<p class='success'>✅ Aadhaar file exists</p>")
                debug_info.append(f"<p><a href='/uploads/{provider['aadhaar_path']}' target='_blank'>View Aadhaar</a></p>")
            else:
                debug_info.append(f"<p class='error'>❌ Aadhaar file NOT found</p>")
        else:
            debug_info.append("<p>📄 No aadhaar uploaded</p>")

        debug_info.append("</div>")

    debug_info.append('<p style="margin-top:30px;"><a href="/admin/providers">← Back to Admin Providers</a></p>')
    debug_info.append('</body></html>')

    return "".join(debug_info)

# ==================== ADMIN ROUTES ====================
@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')

        if email == 'admin@test.com' and password == 'admin123':
            session['admin'] = True
            session['user_type'] = 'admin'
            flash('Admin login successful!', 'success')
            return redirect(url_for('admin_dashboard'))
        else:
            flash('Invalid admin credentials!', 'error')

    return render_template('admin_login.html')

# Allow both /admin and /admin/dashboard
@app.route('/admin')
@app.route('/admin/dashboard')
def admin_dashboard():
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    conn = get_db()

    total_users = conn.execute("SELECT COUNT(*) FROM users WHERE email != 'admin@test.com'").fetchone()[0]
    total_providers = conn.execute("SELECT COUNT(*) FROM service_providers").fetchone()[0]
    total_bookings = conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
    pending_approvals = conn.execute("SELECT COUNT(*) FROM service_providers WHERE status = 'pending'").fetchone()[0]

    try:
        # Sum amount and admin_amount for all payment_to_admin transactions (regardless of status)
        total_collected = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin'"
        ).fetchone()[0]

        total_commission = conn.execute(
            "SELECT COALESCE(SUM(admin_amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin'"
        ).fetchone()[0]

        # Pending payouts are provider_amount where status = 'pending'
        pending_payouts = conn.execute(
            "SELECT COALESCE(SUM(provider_amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin' AND status = 'pending'"
        ).fetchone()[0]
    except sqlite3.OperationalError:
        total_collected = 0
        total_commission = 0
        pending_payouts = 0

    conn.close()

    return render_template(
        'admin_dashboard.html',
        total_users=total_users,
        total_providers=total_providers,
        total_bookings=total_bookings,
        pending_approvals=pending_approvals,
        total_collected=total_collected,
        total_commission=total_commission,
        pending_payouts=pending_payouts
    )

@app.route('/admin/users')
def admin_users():
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    conn = get_db()
    users = conn.execute('''
        SELECT u.*, 
               COALESCE((SELECT COUNT(*) FROM bookings WHERE user_id = u.id), 0) as total_bookings
        FROM users u
        WHERE u.email != 'admin@test.com'
        ORDER BY u.created_at DESC
    ''').fetchall()
    conn.close()

    return render_template('admin_users.html', users=users)

@app.route('/admin/providers')
def admin_providers():
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    filter_status = request.args.get('filter', 'all')

    conn = get_db()

    try:
        conn.execute("SELECT is_banned FROM service_providers LIMIT 1")
    except sqlite3.OperationalError:
        conn.execute("ALTER TABLE service_providers ADD COLUMN is_banned INTEGER DEFAULT 0")
        conn.commit()

    if filter_status == 'banned':
        providers = conn.execute('SELECT * FROM service_providers WHERE is_banned = 1 ORDER BY created_at DESC').fetchall()
    elif filter_status == 'pending':
        providers = conn.execute("SELECT * FROM service_providers WHERE status = 'pending' AND (is_banned = 0 OR is_banned IS NULL) ORDER BY created_at DESC").fetchall()
    elif filter_status == 'approved':
        providers = conn.execute("SELECT * FROM service_providers WHERE status = 'approved' AND (is_banned = 0 OR is_banned IS NULL) ORDER BY created_at DESC").fetchall()
    else:
        providers = conn.execute('SELECT * FROM service_providers ORDER BY created_at DESC').fetchall()

    conn.close()
    return render_template('admin_providers.html', providers=providers)

@app.route('/admin/provider/<int:provider_id>/<action>', methods=['POST'])
def admin_provider_action(provider_id, action):
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    conn = get_db()

    if action == 'approve':
        hourly_rate = request.form.get('hourly_rate', 0)
        daily_rate = request.form.get('daily_rate', 0)
        conn.execute('UPDATE service_providers SET status = ?, hourly_rate = ?, daily_rate = ? WHERE id = ?',
                    ('approved', hourly_rate, daily_rate, provider_id))
        flash('Provider approved successfully!', 'success')
    elif action == 'reject':
        conn.execute('UPDATE service_providers SET status = ? WHERE id = ?', ('rejected', provider_id))
        flash('Provider rejected!', 'success')

    conn.commit()
    conn.close()

    return redirect(url_for('admin_providers'))

@app.route('/admin/bookings')
def admin_bookings():
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    conn = get_db()
    bookings = conn.execute('''
        SELECT b.*, u.name as user_name, u.email as user_email,
               sp.name as provider_name, sp.service_type
        FROM bookings b
        JOIN users u ON b.user_id = u.id
        JOIN service_providers sp ON b.provider_id = sp.id
        ORDER BY b.created_at DESC
    ''').fetchall()

    reviews = conn.execute('''
        SELECT r.*, u.name as user_name, sp.name as provider_name, b.service_type
        FROM reviews r
        JOIN users u ON r.user_id = u.id
        JOIN service_providers sp ON r.provider_id = sp.id
        JOIN bookings b ON r.booking_id = b.id
        ORDER BY r.created_at DESC
    ''').fetchall()

    conn.close()

    return render_template('admin_bookings.html', bookings=bookings, reviews=reviews)

# ===========================
# USER PAYMENT (booking payment)
# ===========================
@app.route('/booking/<int:booking_id>/pay', methods=['GET', 'POST'])
def booking_payment(booking_id):
    if 'user_id' not in session or session.get('user_type') != 'user':
        return redirect(url_for('user_auth'))

    conn = get_db()
    booking = conn.execute('''
        SELECT b.*, sp.name as provider_name, sp.hourly_rate, sp.daily_rate
        FROM bookings b
        JOIN service_providers sp ON b.provider_id = sp.id
        WHERE b.id = ? AND b.user_id = ?
    ''', (booking_id, session['user_id'])).fetchone()

    if not booking:
        conn.close()
        return redirect(url_for('my_bookings'))

    if request.method == 'POST':
        payment_method = request.form.get('payment_method')
        amount = float(request.form.get('amount'))

        # Calculate commission
        admin_amount = round(amount * ADMIN_COMMISSION_PERCENT / 100, 2)
        provider_amount = round(amount - admin_amount, 2)

        # Update booking with payment info
        conn.execute('''
            UPDATE bookings 
            SET payment_status = ?, amount = ?, admin_commission = ?, provider_amount = ?, payment_method = ?
            WHERE id = ?
        ''', ('paid_to_admin', amount, admin_amount, provider_amount, payment_method, booking_id))

        # Record transaction: status 'pending' means admin received and provider payout is pending
        conn.execute('''
            INSERT INTO transactions (booking_id, user_id, provider_id, amount, admin_amount, provider_amount, transaction_type, payment_method, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (booking_id, session['user_id'], booking['provider_id'], amount, admin_amount, provider_amount, 'payment_to_admin', payment_method, 'pending'))

        conn.commit()
        conn.close()

        flash('Payment received successfully! Admin will process provider payout.', 'success')
        return redirect(url_for('my_bookings'))

    conn.close()
    return render_template('booking_payment.html', booking=booking)

# QR / alternative payment route
@app.route('/user/pay/<int:booking_id>', methods=['GET', 'POST'])
def user_pay_booking(booking_id):
    if 'user_id' not in session or session.get('user_type') != 'user':
        return redirect(url_for('user_auth'))

    conn = get_db()
    booking = conn.execute('''
        SELECT b.*, sp.name as provider_name, sp.hourly_rate, sp.service_type
        FROM bookings b JOIN service_providers sp ON b.provider_id = sp.id
        WHERE b.id = ? AND b.user_id = ? AND b.status = 'completed' AND b.payment_status = 'pending'
    ''', (booking_id, session['user_id'])).fetchone()

    if not booking:
        flash('Invalid booking or already paid!', 'error')
        return redirect(url_for('my_bookings'))

    amount = booking['hourly_rate'] or 500  # Default ₹500/hour

    if request.method == 'POST':
        payment_method = request.form.get('payment_method')
        paid_amount = float(request.form.get('amount', amount))

        # Commission calc
        admin_amount = round(paid_amount * ADMIN_COMMISSION_PERCENT / 100, 2)
        provider_amount = round(paid_amount - admin_amount, 2)

        # Save proof screenshot
        proof_path = None
        if 'proof_screenshot' in request.files:
            proof_file = request.files['proof_screenshot']
            if proof_file.filename:
                proof_path = save_uploaded_file(proof_file, 'proofs')

        # Update booking + create transaction (status pending)
        conn.execute('''
            UPDATE bookings SET payment_status='paid_to_admin', amount=?, admin_commission=?, 
            provider_amount=?, payment_method=?, payment_proof_path=?
            WHERE id=?
        ''', (paid_amount, admin_amount, provider_amount, payment_method, proof_path, booking_id))

        conn.execute('''
            INSERT INTO transactions (booking_id, user_id, provider_id, amount, admin_amount, provider_amount, 
                                     payment_method, payment_proof_path, status, transaction_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (booking_id, session['user_id'], booking['provider_id'], paid_amount, admin_amount,
              provider_amount, payment_method, proof_path, 'pending', 'payment_to_admin'))

        conn.commit()
        conn.close()
        flash('Payment proof uploaded! Admin will review & payout provider.', 'success')
        return redirect(url_for('my_bookings'))

    conn.close()
    return render_template('qr_payment.html', booking=booking, amount=amount)

# ===========================
# ADMIN: Payment management
# ===========================
@app.route('/admin/payments')
def admin_payments():
    if not session.get('admin'):
        return redirect(url_for('admin_login'))

    conn = get_db()

    # All payments history (any status)
    payments = conn.execute('''
        SELECT t.*, 
               u.name as user_name, u.phone as user_phone,
               sp.name as provider_name, sp.phone as provider_phone,
               b.service_type, b.booking_date, b.location
        FROM transactions t
        JOIN users u ON t.user_id = u.id
        JOIN service_providers sp ON t.provider_id = sp.id
        JOIN bookings b ON t.booking_id = b.id
        WHERE t.transaction_type = 'payment_to_admin'
        ORDER BY t.created_at DESC
    ''').fetchall()

    # Pending payouts (awaiting admin action)
    pending_transactions = conn.execute('''
        SELECT t.*, u.name as user_name, u.phone as user_phone,
               sp.name as provider_name, sp.phone as provider_phone
        FROM transactions t
        JOIN users u ON t.user_id = u.id
        JOIN service_providers sp ON t.provider_id = sp.id
        WHERE t.transaction_type = 'payment_to_admin' AND t.status = 'pending'
        ORDER BY t.created_at DESC
    ''').fetchall()

    # Calculate totals
    total_collected = conn.execute('SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE transaction_type = ?', ('payment_to_admin',)).fetchone()[0]
    total_commission = conn.execute('SELECT COALESCE(SUM(admin_amount), 0) FROM transactions WHERE transaction_type = ?', ('payment_to_admin',)).fetchone()[0]
    pending_payouts = conn.execute('SELECT COALESCE(SUM(provider_amount), 0) FROM transactions WHERE transaction_type = ? AND status = ?', ('payment_to_admin', 'pending')).fetchone()[0]

    conn.close()

    return render_template('admin_payment.html',
                           payments=payments,
                           total_collected=total_collected,
                           total_commission=total_commission,
                           transactions=pending_transactions,
                           pending_payouts=pending_payouts)

# Admin: Pay provider (after reviewing a pending transaction)
@app.route('/admin/pay_provider/<int:transaction_id>', methods=['POST'])
def admin_pay_provider(transaction_id):
    if not session.get('admin'):
        flash('Access denied!', 'error')
        return redirect(url_for('admin_login'))

    conn = get_db()

    # Get transaction details
    transaction = conn.execute('SELECT * FROM transactions WHERE id = ?', (transaction_id,)).fetchone()

    if not transaction:
        flash('Transaction not found!', 'error')
        conn.close()
        return redirect(url_for('admin_payments'))

    if transaction['status'] != 'pending':
        flash('Transaction is not pending (already processed).', 'error')
        conn.close()
        return redirect(url_for('admin_payments'))

    # Update to paid_to_provider
    conn.execute('UPDATE transactions SET status = ? WHERE id = ?', ('paid_to_provider', transaction_id))

    # Optionally: mark booking payment_status to reflect payout
    try:
        conn.execute('UPDATE bookings SET payment_status = ? WHERE id = ?', ('paid_to_provider', transaction['booking_id']))
    except Exception:
        pass

    conn.commit()

    # Update metrics stored in session (optional convenience)
    update_admin_dashboard_metrics(conn)

    conn.close()

    flash(f'✅ Paid ₹{transaction["provider_amount"]} to provider (transaction #{transaction_id})!', 'success')
    return redirect(url_for('admin_payments'))

def update_admin_dashboard_metrics(conn):
    # Keep totals consistent with dashboard queries
    total_collected = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin'").fetchone()[0]
    admin_commission = conn.execute("SELECT COALESCE(SUM(admin_amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin'").fetchone()[0]
    pending_payments = conn.execute("SELECT COALESCE(SUM(provider_amount), 0) FROM transactions WHERE transaction_type = 'payment_to_admin' AND status = 'pending'").fetchone()[0]

    session['total_collected'] = total_collected
    session['admin_commission'] = admin_commission
    session['pending_payments'] = pending_payments

# Provider earnings page
@app.route('/provider/earnings')
def provider_earnings():
    if not session.get('provider_id'):
        flash('Please login as a provider first!', 'error')
        return redirect(url_for('provider_auth'))

    provider_id = session['provider_id']
    conn = get_db()

    # Get pending and earned amounts
    pending = conn.execute('''
        SELECT COALESCE(SUM(provider_amount), 0)
        FROM transactions
        WHERE provider_id = ? AND status = 'pending'
    ''', (provider_id,)).fetchone()[0]

    earned = conn.execute('''
        SELECT COALESCE(SUM(provider_amount), 0)
        FROM transactions
        WHERE provider_id = ? AND status = 'paid_to_provider'
    ''', (provider_id,)).fetchone()[0]

    # Get transaction rows
    rows = conn.execute('''
        SELECT
            t.id as transaction_id,
            b.id as booking_id,
            u.name as user_name,
            u.phone as user_phone,
            b.service_type as service_type,
            t.provider_amount,
            t.status,
            t.created_at
        FROM transactions t
        JOIN bookings b ON t.booking_id = b.id
        JOIN users u ON b.user_id = u.id
        WHERE t.provider_id = ?
        ORDER BY t.created_at DESC
    ''', (provider_id,)).fetchall()

    conn.close()

    return render_template('provider_earnings.html',
                         pending=pending,
                         earned=earned,
                         rows=rows)

@app.route('/admin/provider/ban/<int:provider_id>/<action>', methods=['POST'])
def admin_ban_provider(provider_id, action):
    if not session.get('admin'):
        flash('Access denied!', 'error')
        return redirect(url_for('admin_login'))

    conn = get_db()

    if action == 'ban':
        conn.execute("UPDATE service_providers SET is_banned = 1 WHERE id = ?", (provider_id,))
        flash('Provider has been banned successfully!', 'success')
    elif action == 'unban':
        conn.execute("UPDATE service_providers SET is_banned = 0 WHERE id = ?", (provider_id,))
        flash('Provider has been unbanned successfully!', 'success')

    conn.commit()
    conn.close()

    return redirect(url_for('admin_providers'))

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out successfully!', 'success')
    return redirect(url_for('landing'))

if __name__ == '__main__':
    # Ensure upload folder exists
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    init_db()
    print("=" * 50)
    print("🚀 Service Booking System Started")
    print("=" * 50)
    print("📂 Upload Folder:", app.config['UPLOAD_FOLDER'])
    print("🌐 Access at: http://127.0.0.1:5000")
    print("🔧 Debug Files: http://127.0.0.1:5000/debug/files (admin only)")
    print("=" * 50)
    app.run(debug=True)