from functools import wraps
from flask import Flask, render_template, request, jsonify, Response, redirect, url_for, session, flash
from werkzeug.middleware.proxy_fix import ProxyFix
import numpy as np
import joblib
import pandas as pd
import json
import os
import csv
import time
from datetime import datetime
import auth
import db
import monitoring

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
app.secret_key = os.getenv('FLASK_SECRET_KEY', 'silexa-local-dev-secret-key')
try:
    db.init_db()
except Exception as db_exc:
    print(f"⚠️ PostgreSQL init skipped/deferred: {db_exc}")

# Global variables
model = None
labels = []

def initialize_model():
    """Initialize the ML model and load labels from PostgreSQL (with CSV fallback)."""
    global model, labels

    try:
        # Load the trained model (same as detect_sign.py)
        if os.path.exists('model.pkl'):
            model = joblib.load('model.pkl')
            print("✅ Model loaded successfully")
            print(f"Model type: {type(model)}")
        else:
            print("❌ model.pkl not found!")
            model = None

        # Load labels from PostgreSQL (with CSV fallback)
        labels = db.get_gesture_labels()
        if labels:
            print(f"✅ Labels loaded ({len(labels)} total): {labels}")
        else:
            print("❌ No gesture labels found in PostgreSQL or gestures.csv!")

    except Exception as e:
        print(f"❌ Error initializing: {e}")
        model = None
        labels = []

def _is_safe_next_url(target):
    return bool(target) and target.startswith('/') and not target.startswith('//')


def login_required(api=False):
    """Require an authenticated session for web pages or JSON API endpoints."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not session.get('user_id'):
                if api:
                    return jsonify({'success': False, 'error': 'Authentication required'}), 401
                flash('Please log in to access this page.', 'warning')
                return redirect(url_for('login', next=request.path))
            return view_func(*args, **kwargs)
        return wrapped
    return decorator


def _get_base_url():
    configured = os.getenv('APP_BASE_URL', '').strip().rstrip('/')
    if configured:
        return configured
    return request.url_root.rstrip('/')


@app.context_processor
def inject_user():
    """Make logged-in user and SEO metadata available to all templates."""
    current_user = None
    if session.get('user_id'):
        current_user = {
            'id': session.get('user_id'),
            'full_name': session.get('user_name'),
            'email': session.get('user_email'),
        }
    return {
        'current_user': current_user,
        'google_site_verification': os.getenv('GOOGLE_SITE_VERIFICATION', '').strip(),
        'canonical_url': f"{_get_base_url()}{request.path}",
        'base_url': _get_base_url(),
    }


@app.route('/robots.txt')
def robots_txt():
    """Serve robots.txt for search engine crawlers."""
    base_url = _get_base_url()
    lines = [
        "User-agent: *",
        "Allow: /",
        "Allow: /about",
        "Allow: /login",
        "Allow: /register",
        "Disallow: /detect",
        "Disallow: /collect",
        "Disallow: /voice-to-sign",
        "Disallow: /letter-to-sign",
        "Disallow: /verify-otp",
        "Disallow: /verify-token/",
        "Disallow: /forgot-password",
        "Disallow: /reset-password/",
        "Disallow: /logout",
        "Disallow: /api/",
        f"Sitemap: {base_url}/sitemap.xml",
    ]
    return Response("\n".join(lines) + "\n", mimetype='text/plain')


@app.route('/sitemap.xml')
def sitemap_xml():
    """Serve sitemap.xml for Google Search Console indexing."""
    base_url = _get_base_url()
    public_paths = [
        ('/', '1.0', 'weekly'),
        ('/about', '0.8', 'monthly'),
        ('/register', '0.6', 'monthly'),
        ('/login', '0.5', 'monthly'),
    ]
    url_entries = "\n".join(
        f"  <url>\n    <loc>{base_url}{path}</loc>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for path, prio, freq in public_paths
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{url_entries}\n"
        "</urlset>\n"
    )
    return Response(xml, mimetype='application/xml')


@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration with Amazon SES 6-digit OTP verification."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    if request.method == 'POST':
        full_name = request.form.get('full_name', '')
        email = request.form.get('email', '')
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('register.html', full_name=full_name, email=email)

        ok, message = auth.register_user(
            full_name,
            email,
            password,
            verification_url_builder=lambda tok: url_for('verify_email_token', token=tok, _external=True),
        )
        if ok:
            session['pending_verification_email'] = email.strip().lower()
            flash(message, 'success')
            return redirect(url_for('verify_otp'))

        flash(message, 'danger')
        return render_template('register.html', full_name=full_name, email=email)

    return render_template('register.html')


@app.route('/verify-otp', methods=['GET', 'POST'])
def verify_otp():
    """Verify the 6-digit Amazon SES OTP before allowing login."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    pending_email = (
        request.args.get('email')
        or session.get('pending_verification_email')
        or ''
    )

    if request.method == 'POST':
        email = request.form.get('email', pending_email)
        otp_code = request.form.get('otp_code', '')
        ok, message = auth.verify_user_otp(email, otp_code)
        if ok:
            session.pop('pending_verification_email', None)
            flash(message, 'success')
            return redirect(url_for('login'))

        session['pending_verification_email'] = email.strip().lower()
        flash(message, 'danger')
        return render_template('verify_otp.html', email=email)

    return render_template('verify_otp.html', email=pending_email)


@app.route('/verify-token/<token>')
def verify_email_token(token):
    """One-click email verification via signed itsdangerous token."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    ok, message = auth.verify_user_token(token)
    if ok:
        session.pop('pending_verification_email', None)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('login'))


@app.route('/resend-otp', methods=['POST'])
def resend_otp():
    """Resend a fresh 6-digit OTP and signed verification link."""
    email = request.form.get('email') or session.get('pending_verification_email', '')
    ok, message = auth.resend_user_otp(
        email,
        verification_url_builder=lambda tok: url_for('verify_email_token', token=tok, _external=True),
    )
    session['pending_verification_email'] = email.strip().lower()
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('verify_otp'))


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Request a signed itsdangerous password reset link."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    if request.method == 'POST':
        email = request.form.get('email', '')
        ok, message = auth.request_password_reset(
            email,
            reset_url_builder=lambda tok: url_for('reset_password', token=tok, _external=True),
        )
        flash(message, 'success' if ok else 'danger')
        if ok:
            return redirect(url_for('login'))
        return render_template('forgot_password.html', email=email)

    return render_template('forgot_password.html')


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Set a new password using a signed itsdangerous reset token."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    ok, _user, err_msg = auth.validate_password_reset_token(token)
    if not ok:
        flash(err_msg, 'danger')
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':
        new_password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        if new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('reset_password.html', token=token)

        reset_ok, message = auth.reset_password_with_token(token, new_password)
        flash(message, 'success' if reset_ok else 'danger')
        if reset_ok:
            return redirect(url_for('login'))
        return render_template('reset_password.html', token=token)

    return render_template('reset_password.html', token=token)


@app.route('/login', methods=['GET', 'POST'])
def login():
    """User login page."""
    if session.get('user_id'):
        return redirect(url_for('index'))

    next_url = request.args.get('next') or request.form.get('next') or ''

    if request.method == 'POST':
        email = request.form.get('email', '')
        password = request.form.get('password', '')
        status, user, message = auth.authenticate_user(email, password)

        if status == 'ok' and user:
            session['user_id'] = user['id']
            session['user_name'] = user['full_name']
            session['user_email'] = user['email']
            monitoring.emit_metric('AuthLoginSuccess', 1.0, 'Count')
            flash(f"Welcome back, {user['full_name']}!", 'success')
            if _is_safe_next_url(next_url):
                return redirect(next_url)
            return redirect(url_for('index'))

        if status == 'unverified' and user:
            session['pending_verification_email'] = user['email']
            flash(message, 'warning')
            return redirect(url_for('verify_otp'))

        monitoring.emit_metric('AuthLoginFailed', 1.0, 'Count')
        flash(message or 'Invalid email or password.', 'danger')
        return render_template('login.html', email=email, next_url=next_url)

    return render_template('login.html', next_url=next_url)


@app.route('/logout')
def logout():
    """Log out the current user."""
    session.clear()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))


@app.route('/health')
def health_check():
    """Health check endpoint for CloudWatch / load balancer / uptime monitoring."""
    db_ok = False
    try:
        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT 1;')
                cur.fetchone()
        db_ok = True
    except Exception:
        db_ok = False

    model_ok = model is not None
    healthy = db_ok and model_ok
    return jsonify({
        'status': 'healthy' if healthy else 'degraded',
        'database': 'ok' if db_ok else 'error',
        'model_loaded': model_ok,
        'labels_count': len(labels),
        'cloudwatch_enabled': monitoring.is_cloudwatch_enabled(),
    }), (200 if healthy else 503)


@app.route('/')
def index():
    """Main page"""
    return render_template('index.html')

@app.route('/collect')
@login_required()
def collect_data():
    """Data collection page"""
    return render_template('collect.html')

@app.route('/detect')
@login_required()
def real_time_detection():
    """Real-time detection page"""
    return render_template('detect.html', labels=labels)

@app.route('/about')
def about():
    """About page with user manual"""
    return render_template('about.html')

@app.route('/letter-to-sign')
@login_required()
def letter_to_sign():
    """Letter to sign language page"""
    return render_template('letter_to_sign.html')

@app.route('/voice-to-sign')
@login_required()
def voice_to_sign():
    """Voice to sign language page"""
    return render_template('voice_to_sign.html')

@app.route('/api/predict', methods=['POST'])
@login_required(api=True)
def predict_gesture():
    """API endpoint for gesture prediction"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON payload provided'})
            
        landmarks = data.get('landmarks', [])

        if len(landmarks) == 42:
            if model is not None:
                t0 = time.perf_counter()
                prediction_array = model.predict([landmarks])
                prediction = prediction_array[0]
                latency_ms = (time.perf_counter() - t0) * 1000.0

                monitoring.emit_metric('PredictionCount', 1.0, 'Count')
                monitoring.emit_metric('PredictionLatencyMs', latency_ms, 'Milliseconds')
                
                # Calculate confidence score if available
                confidence_str = "high"
                if hasattr(model, 'predict_proba'):
                    try:
                        probas = model.predict_proba([landmarks])[0]
                        confidence_val = float(np.max(probas))
                        confidence_str = f"{confidence_val * 100:.1f}%"
                    except Exception:
                        confidence_str = "high"

                return jsonify({
                    'success': True,
                    'prediction': str(prediction),
                    'confidence': confidence_str,
                    'debug_info': {
                        'landmarks_count': len(landmarks),
                        'model_type': str(type(model)),
                        'prediction_type': str(type(prediction))
                    }
                })
            else:
                return jsonify({
                    'success': False,
                    'error': 'Model not loaded - please ensure model.pkl exists'
                })
        else:
            return jsonify({
                'success': False,
                'error': f'Invalid landmarks count: {len(landmarks)}, expected 42'
            })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        })

@app.route('/api/save_gesture', methods=['POST'])
@login_required(api=True)
def save_gesture():
    """API endpoint to save gesture data"""
    try:
        data = request.get_json()
        landmarks = data.get('landmarks', [])
        label = data.get('label', '')
        
        if len(landmarks) == 42 and label:
            storage = db.save_gesture_sample(
                landmarks,
                label,
                user_id=session.get('user_id'),
            )
            return jsonify({
                'success': True,
                'storage': storage,
                'message': f'Gesture "{label}" saved successfully ({storage})'
            })
        else:
            return jsonify({
                'success': False,
                'error': 'Invalid data'
            })
    
    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        })

@app.route('/api/retrain', methods=['POST'])
@login_required(api=True)
def retrain_model():
    """API endpoint to retrain the model"""
    try:
        # Import training logic
        from sklearn.model_selection import train_test_split
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.metrics import classification_report
        
        # Load data from PostgreSQL (or gestures.csv fallback)
        X, y, source = db.load_gesture_dataset()
        
        # Split and train
        X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)
        clf = RandomForestClassifier()
        clf.fit(X_train, y_train)
        
        # Evaluate
        y_pred = clf.predict(X_test)
        accuracy = (y_pred == y_test).mean()
        
        # Save model
        joblib.dump(clf, 'model.pkl')
        
        # Reload the model globally
        global model, labels
        model = clf
        labels = sorted(y.unique())
        
        return jsonify({
            'success': True,
            'source': source,
            'message': f'Model retrained successfully using {source}',
            'accuracy': float(accuracy),
            'total_samples': len(X)
        })
    
    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        })

if __name__ == '__main__':
    # Initialize the model
    print("🚀 Starting SILEXA Web Application...")
    initialize_model()

    # Run the Flask app
    debug_mode = os.getenv('FLASK_DEBUG', 'false').lower() == 'true'
    print("🌐 Starting Flask server on http://localhost:5000")
    app.run(debug=debug_mode, host='0.0.0.0', port=5000)
