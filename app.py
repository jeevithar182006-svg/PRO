"""Main Flask application for AI Study Weakness Analyser."""

from datetime import date, datetime
from functools import wraps
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from config import Config
from models import (
    ActivityLog,
    Analysis,
    Assessment,
    Notification,
    Recommendation,
    StudyPlan,
    StudyProgress,
    Subject,
    Topic,
    User,
    db,
)
from services.ai_assistant import answer_student_question
from services.analysis import build_analytics_summary, run_user_analysis
from services.recommendation import (
    get_ordered_recommendations,
    get_recommendation_study_guide,
    sync_recommendations_for_user,
)
from services.report_generator import generate_assessments_csv, generate_performance_pdf
from services.seed import seed_demo_data
from services.study_planner import generate_smart_plan, recalculate_study_progress

csrf = CSRFProtect()

ACADEMIC_PROGRAMS = [
    "B.Sc. Computer Science",
    "B.Tech / B.E. Computer Science",
    "B.Sc. Data Science",
    "B.C.A. (Bachelor of Computer Applications)",
    "M.C.A. (Master of Computer Applications)",
    "B.Sc. Information Technology",
    "B.Sc. Mathematics / Statistics",
    "B.Tech Electronics & Communication",
    "B.B.A. / B.Com",
    "M.Sc. Computer Science",
    "High School / Competitive Exam Prep",
    "Other",
]


def _is_valid_gmail(email: str) -> bool:
    """Return True if email is a valid @gmail.com address."""
    if not email or " " in email or email.count("@") != 1:
        return False
    local, domain = email.split("@", 1)
    return bool(local) and domain == "gmail.com"


def _resolve_academic_info(form_data) -> str:
    """Resolve academic program from dropdown selection or fallback text input."""
    selected = form_data.get("academic_program", "").strip()
    custom = form_data.get("academic_info_custom", "").strip()
    direct = form_data.get("academic_info", "").strip()
    if selected == "Other":
        return custom or "Other"
    if selected:
        return selected
    return direct


def create_app(config_class=Config) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Ensure instance directory exists for SQLite database
    if not app.config.get("TESTING"):
        instance_dir = app.config["INSTANCE_DIR"]
        if not instance_dir.exists():
            instance_dir.mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    csrf.init_app(app)

    def get_current_user() -> User | None:
        uid = session.get("user_id")
        if not uid:
            return None
        user = db.session.get(User, uid)
        if not user or not user.is_active:
            session.clear()
            return None
        return user

    def log_activity(user_id: int, text: str) -> None:
        db.session.add(ActivityLog(user_id=user_id, activity=text[:255]))
        db.session.commit()

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if not user:
                flash("Please log in to access this page.", "warning")
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped

    def role_required(*roles):
        def decorator(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                user = get_current_user()
                if not user:
                    flash("Please log in to continue.", "warning")
                    return redirect(url_for("login"))
                if user.role not in roles:
                    abort(403)
                return view(*args, **kwargs)

            return wrapped

        return decorator

    @app.context_processor
    def inject_globals():
        user = get_current_user()
        unread_count = 0
        recent_notifs = []
        if user:
            unread_count = Notification.query.filter_by(
                user_id=user.id, is_read=False
            ).count()
            recent_notifs = (
                Notification.query.filter_by(user_id=user.id)
                .order_by(Notification.created_at.desc())
                .limit(5)
                .all()
            )
        return {
            "current_user": user,
            "unread_notifications_count": unread_count,
            "recent_notifications": recent_notifs,
            "gemini_enabled": bool(app.config.get("GEMINI_API_KEY")),
            "academic_programs": ACADEMIC_PROGRAMS,
        }

    # -------------------------------------------------------------------------
    # Error Handlers
    # -------------------------------------------------------------------------
    @app.errorhandler(403)
    def forbidden(_err):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(_err):
        return render_template("errors/404.html"), 404

    # -------------------------------------------------------------------------
    # 1. Public & Authentication Routes
    # -------------------------------------------------------------------------
    @app.route("/")
    def index():
        user = get_current_user()
        if user:
            if user.is_admin:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("student_dashboard"))
        return render_template("index.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if get_current_user():
            return redirect(url_for("index"))

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            if not email or not password:
                flash("Email and password are required.", "danger")
                return render_template("login.html", email=email)

            user = User.query.filter_by(email=email).first()
            if not user or not user.check_password(password):
                flash("Invalid email or password.", "danger")
                return render_template("login.html", email=email)

            if not user.is_active:
                flash("Your account is currently inactive. Contact an administrator.", "danger")
                return render_template("login.html", email=email)

            session.clear()
            session["user_id"] = user.id
            session["user_role"] = user.role
            log_activity(user.id, "Logged in to the platform.")
            flash(f"Welcome back, {user.name}!", "success")

            next_url = request.args.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            return redirect(
                url_for("admin_dashboard" if user.is_admin else "student_dashboard")
            )

        return render_template("login.html")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if get_current_user():
            return redirect(url_for("index"))

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")
            academic_info = _resolve_academic_info(request.form)
            contact_info = request.form.get("contact_info", "").strip()

            errors = []
            if len(name) < 2:
                errors.append("Full name must be at least 2 characters.")
            if not _is_valid_gmail(email):
                errors.append("Please register with a valid Gmail address (@gmail.com).")
            if len(password) < 6:
                errors.append("Password must be at least 6 characters.")
            if password != confirm_password:
                errors.append("Passwords do not match.")
            if User.query.filter_by(email=email).first():
                errors.append("An account with this email already exists.")

            if errors:
                for err in errors:
                    flash(err, "danger")
                return render_template(
                    "register.html",
                    name=name,
                    email=email,
                    academic_info=academic_info,
                    contact_info=contact_info,
                )

            student = User(
                name=name,
                email=email,
                role="student",
                academic_info=academic_info,
                contact_info=contact_info,
                status="active",
            )
            student.set_password(password)
            db.session.add(student)
            db.session.commit()

            db.session.add(
                Notification(
                    user_id=student.id,
                    title="Welcome to AI Study Weakness Analyser",
                    message="Start by adding your subjects, topics, and assessment scores to unlock personalized insights.",
                    notification_type="system",
                )
            )
            db.session.commit()
            log_activity(student.id, "Registered a new student account.")

            flash("Registration successful! Please log in.", "success")
            return redirect(url_for("login"))

        return render_template("register.html")

    @app.route("/logout", methods=["POST", "GET"])
    def logout():
        user = get_current_user()
        if user:
            log_activity(user.id, "Logged out of the platform.")
        session.clear()
        flash("You have been logged out securely.", "info")
        return redirect(url_for("login"))

    # -------------------------------------------------------------------------
    # 2. Student Dashboard
    # -------------------------------------------------------------------------
    @app.route("/student/dashboard")
    @role_required("student")
    def student_dashboard():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        recent_assessments = (
            Assessment.query.filter_by(user_id=user.id)
            .order_by(Assessment.assessment_date.desc(), Assessment.id.desc())
            .limit(6)
            .all()
        )
        recommendations = get_ordered_recommendations(user.id)[:4]
        pending_tasks = (
            StudyPlan.query.filter(
                StudyPlan.user_id == user.id,
                StudyPlan.completion_status != "Completed",
            )
            .order_by(StudyPlan.study_date.asc())
            .limit(5)
            .all()
        )
        return render_template(
            "student_dashboard.html",
            summary=summary,
            recent_assessments=recent_assessments,
            recommendations=recommendations,
            pending_tasks=pending_tasks,
        )

    # -------------------------------------------------------------------------
    # 3. Subject Management
    # -------------------------------------------------------------------------
    @app.route("/subjects")
    @login_required
    def subjects_list():
        user = get_current_user()
        search = request.args.get("search", "").strip()
        semester = request.args.get("semester", "").strip()

        query = Subject.query
        if not user.is_admin:
            query = query.filter_by(user_id=user.id)

        if search:
            like = f"%{search}%"
            query = query.filter(
                db.or_(
                    Subject.subject_name.ilike(like),
                    Subject.subject_code.ilike(like),
                )
            )
        if semester:
            query = query.filter(Subject.semester == semester)

        subjects = query.order_by(Subject.subject_name.asc()).all()
        semesters_query = Subject.query if user.is_admin else Subject.query.filter_by(user_id=user.id)
        semesters = sorted({s.semester for s in semesters_query.all() if s.semester})

        return render_template(
            "subjects/list.html",
            subjects=subjects,
            search=search,
            selected_semester=semester,
            semesters=semesters,
        )

    @app.route("/subjects/add", methods=["GET", "POST"])
    @login_required
    def subjects_add():
        user = get_current_user()
        students = User.query.filter_by(role="student").order_by(User.name.asc()).all() if user.is_admin else []

        if request.method == "POST":
            subject_name = request.form.get("subject_name", "").strip()
            subject_code = request.form.get("subject_code", "").strip().upper()
            semester = request.form.get("semester", "").strip()
            description = request.form.get("description", "").strip()
            owner_id = user.id
            if user.is_admin and request.form.get("user_id"):
                owner_id = int(request.form.get("user_id"))

            if not subject_name or not subject_code or not semester:
                flash("Subject name, subject code, and semester are required.", "danger")
                return render_template("subjects/add.html", students=students)

            duplicate = Subject.query.filter_by(
                user_id=owner_id, subject_code=subject_code
            ).first()
            if duplicate:
                flash(f"Subject code '{subject_code}' already exists for this student.", "danger")
                return render_template("subjects/add.html", students=students)

            subj = Subject(
                subject_name=subject_name,
                subject_code=subject_code,
                semester=semester,
                description=description,
                user_id=owner_id,
            )
            db.session.add(subj)
            db.session.commit()
            log_activity(user.id, f"Added subject {subject_code} ({subject_name}).")
            flash("Subject added successfully.", "success")
            return redirect(url_for("subjects_list"))

        return render_template("subjects/add.html", students=students)

    @app.route("/subjects/<int:subject_id>")
    @login_required
    def subjects_view(subject_id: int):
        user = get_current_user()
        subject = db.session.get(Subject, subject_id)
        if not subject:
            abort(404)
        if not user.is_admin and subject.user_id != user.id:
            abort(403)

        topics = Topic.query.filter_by(subject_id=subject.id).order_by(Topic.topic_name.asc()).all()
        analyses = {
            a.topic_id: a
            for a in Analysis.query.filter_by(
                user_id=subject.user_id, subject_id=subject.id
            ).all()
        }
        assessments = (
            Assessment.query.filter_by(subject_id=subject.id, user_id=subject.user_id)
            .order_by(Assessment.assessment_date.desc())
            .all()
        )
        subj_avg = (
            round(sum(a.percentage for a in assessments) / len(assessments), 2)
            if assessments
            else None
        )
        return render_template(
            "subjects/view.html",
            subject=subject,
            topics=topics,
            analyses=analyses,
            assessments=assessments,
            subj_avg=subj_avg,
        )

    @app.route("/subjects/<int:subject_id>/edit", methods=["GET", "POST"])
    @login_required
    def subjects_edit(subject_id: int):
        user = get_current_user()
        subject = db.session.get(Subject, subject_id)
        if not subject:
            abort(404)
        if not user.is_admin and subject.user_id != user.id:
            abort(403)

        if request.method == "POST":
            subject_name = request.form.get("subject_name", "").strip()
            subject_code = request.form.get("subject_code", "").strip().upper()
            semester = request.form.get("semester", "").strip()
            description = request.form.get("description", "").strip()

            if not subject_name or not subject_code or not semester:
                flash("Subject name, subject code, and semester are required.", "danger")
                return render_template("subjects/edit.html", subject=subject)

            conflict = Subject.query.filter(
                Subject.user_id == subject.user_id,
                Subject.subject_code == subject_code,
                Subject.id != subject.id,
            ).first()
            if conflict:
                flash(f"Another subject already uses code '{subject_code}'.", "danger")
                return render_template("subjects/edit.html", subject=subject)

            subject.subject_name = subject_name
            subject.subject_code = subject_code
            subject.semester = semester
            subject.description = description
            db.session.commit()
            log_activity(user.id, f"Updated subject {subject.subject_code}.")
            flash("Subject updated successfully.", "success")
            return redirect(url_for("subjects_view", subject_id=subject.id))

        return render_template("subjects/edit.html", subject=subject)

    @app.route("/subjects/<int:subject_id>/delete", methods=["POST"])
    @login_required
    def subjects_delete(subject_id: int):
        user = get_current_user()
        subject = db.session.get(Subject, subject_id)
        if not subject:
            abort(404)
        if not user.is_admin and subject.user_id != user.id:
            abort(403)

        owner_id = subject.user_id
        code = subject.subject_code
        db.session.delete(subject)
        db.session.commit()
        run_user_analysis(owner_id, notify=False)
        sync_recommendations_for_user(owner_id)
        recalculate_study_progress(owner_id)
        log_activity(user.id, f"Deleted subject {code}.")
        flash("Subject and its related records were deleted.", "info")
        return redirect(url_for("subjects_list"))

    # -------------------------------------------------------------------------
    # 4. Topic Management
    # -------------------------------------------------------------------------
    @app.route("/topics")
    @login_required
    def topics_list():
        user = get_current_user()
        subject_filter = request.args.get("subject_id", type=int)
        status_filter = request.args.get("status", "").strip()

        subj_query = Subject.query if user.is_admin else Subject.query.filter_by(user_id=user.id)
        subjects = subj_query.order_by(Subject.subject_name.asc()).all()

        topic_query = Topic.query.join(Subject)
        if not user.is_admin:
            topic_query = topic_query.filter(Subject.user_id == user.id)
        if subject_filter:
            topic_query = topic_query.filter(Topic.subject_id == subject_filter)

        topics = topic_query.order_by(Topic.topic_name.asc()).all()

        analysis_map = {}
        for t in topics:
            a = Analysis.query.filter_by(
                user_id=t.subject.user_id, topic_id=t.id
            ).first()
            analysis_map[t.id] = a

        if status_filter:
            if status_filter == "Not Assessed":
                topics = [t for t in topics if t.id not in analysis_map or analysis_map[t.id] is None]
            else:
                topics = [
                    t
                    for t in topics
                    if analysis_map.get(t.id)
                    and analysis_map[t.id].performance_status == status_filter
                ]

        return render_template(
            "topics/list.html",
            topics=topics,
            subjects=subjects,
            analysis_map=analysis_map,
            selected_subject=subject_filter,
            selected_status=status_filter,
        )

    @app.route("/topics/add", methods=["GET", "POST"])
    @login_required
    def topics_add():
        user = get_current_user()
        subj_query = Subject.query if user.is_admin else Subject.query.filter_by(user_id=user.id)
        subjects = subj_query.order_by(Subject.subject_name.asc()).all()
        preselect_subject = request.args.get("subject_id", type=int)

        if request.method == "POST":
            subject_id = request.form.get("subject_id", type=int)
            topic_name = request.form.get("topic_name", "").strip()
            description = request.form.get("description", "").strip()

            subject = db.session.get(Subject, subject_id) if subject_id else None
            if not subject or (not user.is_admin and subject.user_id != user.id):
                flash("Please select a valid subject.", "danger")
                return render_template("topics/add.html", subjects=subjects, preselect_subject=preselect_subject)

            if not topic_name:
                flash("Topic name is required.", "danger")
                return render_template("topics/add.html", subjects=subjects, preselect_subject=subject_id)

            topic = Topic(
                topic_name=topic_name,
                description=description,
                subject_id=subject.id,
            )
            db.session.add(topic)
            db.session.commit()
            log_activity(user.id, f"Added topic '{topic_name}' under {subject.subject_code}.")
            flash("Topic added successfully.", "success")
            return redirect(url_for("topics_list"))

        return render_template(
            "topics/add.html", subjects=subjects, preselect_subject=preselect_subject
        )

    @app.route("/topics/<int:topic_id>/edit", methods=["GET", "POST"])
    @login_required
    def topics_edit(topic_id: int):
        user = get_current_user()
        topic = db.session.get(Topic, topic_id)
        if not topic:
            abort(404)
        if not user.is_admin and topic.subject.user_id != user.id:
            abort(403)

        subj_query = (
            Subject.query
            if user.is_admin
            else Subject.query.filter_by(user_id=user.id)
        )
        subjects = subj_query.order_by(Subject.subject_name.asc()).all()

        topic_assessments = (
            Assessment.query.filter_by(topic_id=topic.id, user_id=topic.subject.user_id)
            .order_by(Assessment.assessment_date.desc())
            .all()
        )
        topic_analysis = Analysis.query.filter_by(
            topic_id=topic.id, user_id=topic.subject.user_id
        ).first()

        if request.method == "POST":
            topic_name = request.form.get("topic_name", "").strip()
            description = request.form.get("description", "").strip()
            new_subject_id = request.form.get("subject_id", type=int)

            new_subj = db.session.get(Subject, new_subject_id) if new_subject_id else None
            if not new_subj or (not user.is_admin and new_subj.user_id != user.id):
                flash("Invalid subject selected.", "danger")
                return render_template(
                    "topics/edit.html",
                    topic=topic,
                    subjects=subjects,
                    topic_assessments=topic_assessments,
                    topic_analysis=topic_analysis,
                )

            if not topic_name:
                flash("Topic name is required.", "danger")
                return render_template(
                    "topics/edit.html",
                    topic=topic,
                    subjects=subjects,
                    topic_assessments=topic_assessments,
                    topic_analysis=topic_analysis,
                )

            topic.topic_name = topic_name
            topic.description = description
            topic.subject_id = new_subj.id
            # Keep assessments aligned if subject changed
            for a in topic.assessments:
                a.subject_id = new_subj.id
            db.session.commit()
            run_user_analysis(new_subj.user_id, notify=False)
            log_activity(user.id, f"Updated topic '{topic.topic_name}'.")
            flash("Topic updated successfully.", "success")
            return redirect(url_for("topics_list"))

        return render_template(
            "topics/edit.html",
            topic=topic,
            subjects=subjects,
            topic_assessments=topic_assessments,
            topic_analysis=topic_analysis,
        )

    @app.route("/topics/<int:topic_id>/delete", methods=["POST"])
    @login_required
    def topics_delete(topic_id: int):
        user = get_current_user()
        topic = db.session.get(Topic, topic_id)
        if not topic:
            abort(404)
        if not user.is_admin and topic.subject.user_id != user.id:
            abort(403)

        owner_id = topic.subject.user_id
        name = topic.topic_name
        db.session.delete(topic)
        db.session.commit()
        run_user_analysis(owner_id, notify=False)
        sync_recommendations_for_user(owner_id)
        recalculate_study_progress(owner_id)
        log_activity(user.id, f"Deleted topic '{name}'.")
        flash("Topic deleted successfully.", "info")
        return redirect(url_for("topics_list"))

    @app.route("/api/subjects/<int:subject_id>/topics")
    @login_required
    def api_topics_by_subject(subject_id: int):
        user = get_current_user()
        subject = db.session.get(Subject, subject_id)
        if not subject:
            return jsonify({"topics": []}), 404
        if not user.is_admin and subject.user_id != user.id:
            return jsonify({"error": "Forbidden"}), 403
        topics = Topic.query.filter_by(subject_id=subject.id).order_by(Topic.topic_name.asc()).all()
        return jsonify(
            {"topics": [{"id": t.id, "name": t.topic_name} for t in topics]}
        )

    # -------------------------------------------------------------------------
    # 5. Assessment Management
    # -------------------------------------------------------------------------
    def _validate_assessment_form(form_data, user: User):
        assessment_name = form_data.get("assessment_name", "").strip()
        subject_id = form_data.get("subject_id", type=int)
        topic_id = form_data.get("topic_id", type=int)
        marks_raw = form_data.get("marks_obtained", "").strip()
        total_raw = form_data.get("total_marks", "").strip()
        date_raw = form_data.get("assessment_date", "").strip()
        remarks = form_data.get("remarks", "").strip()

        errors = []
        if not assessment_name:
            errors.append("Assessment name is required.")

        subject = db.session.get(Subject, subject_id) if subject_id else None
        topic = db.session.get(Topic, topic_id) if topic_id else None

        if not subject or (not user.is_admin and subject.user_id != user.id):
            errors.append("Please select a valid subject.")
        if not topic or not subject or topic.subject_id != subject.id:
            errors.append("Please select a valid topic belonging to the chosen subject.")

        marks_val = None
        total_val = None
        try:
            marks_val = float(marks_raw)
            total_val = float(total_raw)
            if total_val <= 0:
                errors.append("Maximum marks must be greater than zero.")
            elif marks_val < 0:
                errors.append("Marks obtained cannot be negative.")
            elif marks_val > total_val:
                errors.append("Marks obtained cannot exceed maximum marks.")
        except ValueError:
            errors.append("Marks obtained and maximum marks must be valid numbers.")

        parsed_date = None
        try:
            parsed_date = datetime.strptime(date_raw, "%Y-%m-%d").date()
        except ValueError:
            errors.append("Please provide a valid assessment date (YYYY-MM-DD).")

        return {
            "errors": errors,
            "assessment_name": assessment_name,
            "subject": subject,
            "topic": topic,
            "marks_obtained": marks_val,
            "total_marks": total_val,
            "assessment_date": parsed_date,
            "remarks": remarks,
        }

    @app.route("/assessments")
    @login_required
    def assessments_list():
        user = get_current_user()
        subject_filter = request.args.get("subject_id", type=int)
        search = request.args.get("search", "").strip()

        subj_query = Subject.query if user.is_admin else Subject.query.filter_by(user_id=user.id)
        subjects = subj_query.order_by(Subject.subject_name.asc()).all()

        query = Assessment.query
        if not user.is_admin:
            query = query.filter_by(user_id=user.id)
        if subject_filter:
            query = query.filter_by(subject_id=subject_filter)
        if search:
            query = query.filter(Assessment.assessment_name.ilike(f"%{search}%"))

        assessments = query.order_by(
            Assessment.assessment_date.desc(), Assessment.id.desc()
        ).all()
        return render_template(
            "assessments/list.html",
            assessments=assessments,
            subjects=subjects,
            selected_subject=subject_filter,
            search=search,
        )

    @app.route("/assessments/add", methods=["GET", "POST"])
    @login_required
    def assessments_add():
        user = get_current_user()
        subj_query = Subject.query if user.is_admin else Subject.query.filter_by(user_id=user.id)
        subjects = subj_query.order_by(Subject.subject_name.asc()).all()
        topics_query = Topic.query.join(Subject)
        if not user.is_admin:
            topics_query = topics_query.filter(Subject.user_id == user.id)
        topics = topics_query.order_by(Topic.topic_name.asc()).all()

        if request.method == "POST":
            parsed = _validate_assessment_form(request.form, user)
            if parsed["errors"]:
                for err in parsed["errors"]:
                    flash(err, "danger")
                return render_template(
                    "assessments/add.html",
                    subjects=subjects,
                    topics=topics,
                    today=date.today().isoformat(),
                )

            pct = Assessment.compute_percentage(
                parsed["marks_obtained"], parsed["total_marks"]
            )
            owner_id = parsed["subject"].user_id
            assessment = Assessment(
                assessment_name=parsed["assessment_name"],
                subject_id=parsed["subject"].id,
                topic_id=parsed["topic"].id,
                user_id=owner_id,
                marks_obtained=parsed["marks_obtained"],
                total_marks=parsed["total_marks"],
                percentage=pct,
                assessment_date=parsed["assessment_date"],
                remarks=parsed["remarks"],
            )
            db.session.add(assessment)
            db.session.commit()

            run_user_analysis(owner_id, notify=True)
            sync_recommendations_for_user(owner_id)
            log_activity(
                user.id,
                f"Recorded assessment '{assessment.assessment_name}' ({pct}%).",
            )
            flash(
                f"Assessment saved ({pct}%). Weakness analysis updated automatically.",
                "success",
            )
            return redirect(url_for("assessments_list"))

        return render_template(
            "assessments/add.html",
            subjects=subjects,
            topics=topics,
            today=date.today().isoformat(),
        )

    @app.route("/assessments/<int:assessment_id>/edit", methods=["GET", "POST"])
    @login_required
    def assessments_edit(assessment_id: int):
        user = get_current_user()
        assessment = db.session.get(Assessment, assessment_id)
        if not assessment:
            abort(404)
        if not user.is_admin and assessment.user_id != user.id:
            abort(403)

        subjects = (
            Subject.query.filter_by(user_id=assessment.user_id)
            .order_by(Subject.subject_name.asc())
            .all()
        )
        topics = (
            Topic.query.join(Subject)
            .filter(Subject.user_id == assessment.user_id)
            .order_by(Topic.topic_name.asc())
            .all()
        )

        if request.method == "POST":
            parsed = _validate_assessment_form(request.form, user)
            if parsed["errors"]:
                for err in parsed["errors"]:
                    flash(err, "danger")
                return render_template(
                    "assessments/edit.html",
                    assessment=assessment,
                    subjects=subjects,
                    topics=topics,
                )

            pct = Assessment.compute_percentage(
                parsed["marks_obtained"], parsed["total_marks"]
            )
            assessment.assessment_name = parsed["assessment_name"]
            assessment.subject_id = parsed["subject"].id
            assessment.topic_id = parsed["topic"].id
            assessment.marks_obtained = parsed["marks_obtained"]
            assessment.total_marks = parsed["total_marks"]
            assessment.percentage = pct
            assessment.assessment_date = parsed["assessment_date"]
            assessment.remarks = parsed["remarks"]
            db.session.commit()

            run_user_analysis(assessment.user_id, notify=True)
            sync_recommendations_for_user(assessment.user_id)
            log_activity(
                user.id,
                f"Updated assessment '{assessment.assessment_name}' ({pct}%).",
            )
            flash("Assessment updated and performance analysis refreshed.", "success")
            return redirect(url_for("assessments_list"))

        return render_template(
            "assessments/edit.html",
            assessment=assessment,
            subjects=subjects,
            topics=topics,
        )

    @app.route("/assessments/<int:assessment_id>/delete", methods=["POST"])
    @login_required
    def assessments_delete(assessment_id: int):
        user = get_current_user()
        assessment = db.session.get(Assessment, assessment_id)
        if not assessment:
            abort(404)
        if not user.is_admin and assessment.user_id != user.id:
            abort(403)

        owner_id = assessment.user_id
        name = assessment.assessment_name
        db.session.delete(assessment)
        db.session.commit()
        run_user_analysis(owner_id, notify=False)
        sync_recommendations_for_user(owner_id)
        log_activity(user.id, f"Deleted assessment '{name}'.")
        flash("Assessment deleted and analysis recalculated.", "info")
        return redirect(url_for("assessments_list"))

    @app.route("/assessments/history")
    @login_required
    def assessments_history():
        user = get_current_user()
        query = Assessment.query if user.is_admin else Assessment.query.filter_by(user_id=user.id)
        assessments = query.order_by(
            Assessment.assessment_date.desc(), Assessment.id.desc()
        ).all()
        return render_template("assessments/history.html", assessments=assessments)

    # -------------------------------------------------------------------------
    # 6 & 8. AI Weakness Detection & Performance Analytics
    # -------------------------------------------------------------------------
    @app.route("/analysis")
    @role_required("student")
    def analysis_overview():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        return render_template("analysis/overview.html", summary=summary)

    @app.route("/analysis/run", methods=["POST"])
    @role_required("student")
    def analysis_run():
        user = get_current_user()
        run_user_analysis(user.id, notify=True)
        sync_recommendations_for_user(user.id)
        log_activity(user.id, "Ran AI weakness detection analysis.")
        flash("AI weakness analysis and recommendations updated.", "success")
        return redirect(url_for("analysis_overview"))

    @app.route("/analysis/subjects")
    @role_required("student")
    def analysis_subjects():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        return render_template("analysis/subject_analysis.html", summary=summary)

    @app.route("/analysis/topics")
    @role_required("student")
    def analysis_topics():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        return render_template("analysis/topic_analysis.html", summary=summary)

    @app.route("/analysis/weakness-report")
    @role_required("student")
    def analysis_weakness_report():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        recommendations = get_ordered_recommendations(user.id)
        return render_template(
            "analysis/weakness_report.html",
            summary=summary,
            recommendations=recommendations,
        )

    # -------------------------------------------------------------------------
    # 7. AI Study Recommendations
    # -------------------------------------------------------------------------
    @app.route("/recommendations")
    @role_required("student")
    def recommendations_list():
        user = get_current_user()
        recommendations = get_ordered_recommendations(user.id)
        return render_template(
            "recommendations/list.html", recommendations=recommendations
        )

    @app.route("/recommendations/<int:rec_id>")
    @role_required("student")
    def recommendations_view(rec_id: int):
        user = get_current_user()
        rec = db.session.get(Recommendation, rec_id)
        if not rec:
            abort(404)
        if rec.user_id != user.id:
            abort(403)
        guide = get_recommendation_study_guide(rec)
        return render_template(
            "recommendations/view.html", recommendation=rec, guide=guide
        )

    @app.route("/recommendations/<int:rec_id>/status", methods=["POST"])
    @role_required("student")
    def recommendations_update_status(rec_id: int):
        user = get_current_user()
        rec = db.session.get(Recommendation, rec_id)
        if not rec:
            abort(404)
        if rec.user_id != user.id:
            abort(403)

        new_status = request.form.get("status", "").strip()
        if new_status in {"Pending", "In Progress", "Completed"}:
            rec.status = new_status
            db.session.commit()
            log_activity(user.id, f"Marked recommendation #{rec.id} as {new_status}.")
            flash(f"Recommendation marked as {new_status}.", "success")
        return redirect(request.referrer or url_for("recommendations_list"))

    # -------------------------------------------------------------------------
    # 9 & 11. Smart Study Planner & Progress Tracking
    # -------------------------------------------------------------------------
    @app.route("/study-planner")
    @role_required("student")
    def study_planner():
        user = get_current_user()
        status_filter = request.args.get("status", "").strip()
        query = StudyPlan.query.filter_by(user_id=user.id)
        if status_filter:
            query = query.filter_by(completion_status=status_filter)
        plans = query.order_by(StudyPlan.study_date.asc(), StudyPlan.id.asc()).all()

        progress_items = (
            StudyProgress.query.filter_by(user_id=user.id)
            .order_by(StudyProgress.progress_percentage.desc())
            .all()
        )
        total_plans = StudyPlan.query.filter_by(user_id=user.id).count()
        completed_plans = StudyPlan.query.filter_by(
            user_id=user.id, completion_status="Completed"
        ).count()

        return render_template(
            "study_planner/planner.html",
            plans=plans,
            progress_items=progress_items,
            total_plans=total_plans,
            completed_plans=completed_plans,
            selected_status=status_filter,
        )

    @app.route("/study-planner/add", methods=["GET", "POST"])
    @role_required("student")
    def study_planner_add():
        user = get_current_user()
        topics = (
            Topic.query.join(Subject)
            .filter(Subject.user_id == user.id)
            .order_by(Topic.topic_name.asc())
            .all()
        )
        if request.method == "POST":
            topic_id = request.form.get("topic_id", type=int)
            date_raw = request.form.get("study_date", "").strip()
            duration = request.form.get("duration", type=int)
            task_description = request.form.get("task_description", "").strip()

            topic = (
                Topic.query.join(Subject)
                .filter(Topic.id == topic_id, Subject.user_id == user.id)
                .first()
                if topic_id
                else None
            )
            errors = []
            if not topic:
                errors.append("Please select a valid topic.")
            try:
                parsed_date = datetime.strptime(date_raw, "%Y-%m-%d").date()
            except ValueError:
                parsed_date = None
                errors.append("Please provide a valid study date.")
            if not duration or duration <= 0:
                errors.append("Duration must be greater than zero minutes.")
            if not task_description:
                errors.append("Task description is required.")

            if errors:
                for err in errors:
                    flash(err, "danger")
                return render_template(
                    "study_planner/add_task.html",
                    topics=topics,
                    today=date.today().isoformat(),
                )

            plan = StudyPlan(
                user_id=user.id,
                topic_id=topic.id,
                study_date=parsed_date,
                duration=duration,
                task_description=task_description,
                completion_status="Pending",
            )
            db.session.add(plan)
            db.session.commit()
            recalculate_study_progress(user.id, topic.id)
            log_activity(user.id, f"Scheduled study task for '{topic.topic_name}'.")
            flash("Study task added to your planner.", "success")
            return redirect(url_for("study_planner"))

        return render_template(
            "study_planner/add_task.html",
            topics=topics,
            today=date.today().isoformat(),
        )

    @app.route("/study-planner/generate", methods=["POST"])
    @role_required("student")
    def study_planner_generate():
        user = get_current_user()
        days = request.form.get("days", 7, type=int)
        daily_minutes = request.form.get("daily_minutes", 90, type=int)
        created = generate_smart_plan(
            user.id, start_date=date.today(), days=days, daily_minutes=daily_minutes
        )
        if created:
            log_activity(user.id, f"Generated {len(created)} smart study sessions.")
            flash(
                f"Generated {len(created)} personalized study sessions prioritizing weak topics!",
                "success",
            )
        else:
            flash(
                "No new sessions generated. Add topics or clear overlapping dates first.",
                "info",
            )
        return redirect(url_for("study_planner"))

    @app.route("/study-planner/<int:plan_id>/status", methods=["POST"])
    @role_required("student")
    def study_planner_status(plan_id: int):
        user = get_current_user()
        plan = db.session.get(StudyPlan, plan_id)
        if not plan:
            abort(404)
        if plan.user_id != user.id:
            abort(403)

        new_status = request.form.get("completion_status", "").strip()
        if new_status in {"Pending", "In Progress", "Completed"}:
            plan.completion_status = new_status
            db.session.commit()
            recalculate_study_progress(user.id, plan.topic_id)
            log_activity(user.id, f"Updated study task #{plan.id} to {new_status}.")
            flash(f"Study task updated to {new_status}.", "success")
        return redirect(url_for("study_planner"))

    @app.route("/study-planner/<int:plan_id>/delete", methods=["POST"])
    @role_required("student")
    def study_planner_delete(plan_id: int):
        user = get_current_user()
        plan = db.session.get(StudyPlan, plan_id)
        if not plan:
            abort(404)
        if plan.user_id != user.id:
            abort(403)
        tid = plan.topic_id
        db.session.delete(plan)
        db.session.commit()
        recalculate_study_progress(user.id, tid)
        flash("Study task removed.", "info")
        return redirect(url_for("study_planner"))

    @app.route("/study-planner/progress")
    @role_required("student")
    def study_progress():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        progress_items = (
            StudyProgress.query.filter_by(user_id=user.id)
            .order_by(StudyProgress.last_updated.desc())
            .all()
        )
        return render_template(
            "study_planner/progress.html",
            summary=summary,
            progress_items=progress_items,
        )

    # -------------------------------------------------------------------------
    # 10. AI Study Assistant
    # -------------------------------------------------------------------------
    @app.route("/assistant", methods=["GET", "POST"])
    @role_required("student")
    def ai_assistant():
        user = get_current_user()
        topics = (
            Topic.query.join(Subject)
            .filter(Subject.user_id == user.id)
            .order_by(Topic.topic_name.asc())
            .all()
        )
        weak_analyses = Analysis.query.filter_by(
            user_id=user.id, performance_status="Weak"
        ).all()

        result = None
        selected_topic_id = request.args.get("topic_id", type=int)
        question = ""
        mode = "qa"

        if request.method == "POST":
            question = request.form.get("question", "").strip()
            mode = request.form.get("mode", "qa").strip()
            selected_topic_id = request.form.get("topic_id", type=int)
            result = answer_student_question(
                user_id=user.id,
                question=question,
                mode=mode,
                topic_id=selected_topic_id,
            )
            log_activity(user.id, f"Consulted AI Study Assistant ({mode}).")

        return render_template(
            "assistant/chat.html",
            topics=topics,
            weak_analyses=weak_analyses,
            result=result,
            selected_topic_id=selected_topic_id,
            question=question,
            mode=mode,
        )

    # -------------------------------------------------------------------------
    # 12. Reports & Exports
    # -------------------------------------------------------------------------
    @app.route("/reports")
    @role_required("student")
    def reports_index():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        return render_template("reports/index.html", summary=summary)

    @app.route("/reports/performance")
    @role_required("student")
    def reports_performance():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        recommendations = get_ordered_recommendations(user.id)
        return render_template(
            "reports/performance_report.html",
            summary=summary,
            recommendations=recommendations,
            generated_on=datetime.now().strftime("%Y-%m-%d %H:%M"),
        )

    @app.route("/reports/export/pdf")
    @role_required("student")
    def reports_export_pdf():
        user = get_current_user()
        summary = build_analytics_summary(user.id)
        recommendations = get_ordered_recommendations(user.id)
        pdf_buffer = generate_performance_pdf(user, summary, recommendations)
        log_activity(user.id, "Exported academic performance report as PDF.")
        return send_file(
            pdf_buffer,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"study_weakness_report_{user.id}.pdf",
        )

    @app.route("/reports/export/csv")
    @role_required("student")
    def reports_export_csv():
        user = get_current_user()
        assessments = (
            Assessment.query.filter_by(user_id=user.id)
            .order_by(Assessment.assessment_date.desc())
            .all()
        )
        csv_data = generate_assessments_csv(assessments)
        log_activity(user.id, "Exported assessment history as CSV.")
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename=assessments_{user.id}.csv"
            },
        )

    # -------------------------------------------------------------------------
    # 13. Notifications & Reminders
    # -------------------------------------------------------------------------
    @app.route("/notifications")
    @login_required
    def notifications_list():
        user = get_current_user()
        notifications = (
            Notification.query.filter_by(user_id=user.id)
            .order_by(Notification.created_at.desc())
            .all()
        )
        return render_template(
            "notifications/list.html", notifications=notifications
        )

    @app.route("/notifications/<int:notif_id>/read", methods=["POST"])
    @login_required
    def notifications_mark_read(notif_id: int):
        user = get_current_user()
        notif = db.session.get(Notification, notif_id)
        if not notif:
            abort(404)
        if notif.user_id != user.id:
            abort(403)
        notif.is_read = True
        db.session.commit()
        return redirect(url_for("notifications_list"))

    @app.route("/notifications/read-all", methods=["POST"])
    @login_required
    def notifications_read_all():
        user = get_current_user()
        Notification.query.filter_by(user_id=user.id, is_read=False).update(
            {"is_read": True}
        )
        db.session.commit()
        flash("All notifications marked as read.", "success")
        return redirect(url_for("notifications_list"))

    # -------------------------------------------------------------------------
    # 14. Admin Management
    # -------------------------------------------------------------------------
    @app.route("/admin/dashboard")
    @role_required("admin")
    def admin_dashboard():
        search = request.args.get("search", "").strip()
        status_filter = request.args.get("status", "").strip()

        student_query = User.query.filter_by(role="student")
        if search:
            like = f"%{search}%"
            student_query = student_query.filter(
                db.or_(User.name.ilike(like), User.email.ilike(like))
            )
        if status_filter:
            student_query = student_query.filter_by(status=status_filter)

        students = student_query.order_by(User.created_at.desc()).all()

        student_summaries = []
        for s in students:
            assessments = Assessment.query.filter_by(user_id=s.id).all()
            avg_pct = (
                round(sum(a.percentage for a in assessments) / len(assessments), 2)
                if assessments
                else None
            )
            weak_count = Analysis.query.filter_by(
                user_id=s.id, performance_status="Weak"
            ).count()
            student_summaries.append(
                {
                    "user": s,
                    "subject_count": Subject.query.filter_by(user_id=s.id).count(),
                    "assessment_count": len(assessments),
                    "average_percentage": avg_pct,
                    "weak_count": weak_count,
                }
            )

        stats = {
            "total_students": User.query.filter_by(role="student").count(),
            "active_students": User.query.filter_by(
                role="student", status="active"
            ).count(),
            "total_subjects": Subject.query.count(),
            "total_topics": Topic.query.count(),
            "total_assessments": Assessment.query.count(),
            "weak_topics_system": Analysis.query.filter_by(
                performance_status="Weak"
            ).count(),
        }
        recent_logs = (
            ActivityLog.query.order_by(ActivityLog.created_at.desc()).limit(12).all()
        )
        return render_template(
            "admin_dashboard.html",
            stats=stats,
            student_summaries=student_summaries,
            recent_logs=recent_logs,
            search=search,
            selected_status=status_filter,
        )

    @app.route("/admin/students/<int:user_id>/toggle-status", methods=["POST"])
    @role_required("admin")
    def admin_toggle_student_status(user_id: int):
        admin_user = get_current_user()
        student = db.session.get(User, user_id)
        if not student or student.role != "student":
            abort(404)
        student.status = "inactive" if student.status == "active" else "active"
        db.session.commit()
        log_activity(
            admin_user.id,
            f"Changed status of {student.email} to {student.status}.",
        )
        flash(f"{student.name}'s account is now {student.status}.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/students/<int:user_id>/summary")
    @role_required("admin")
    def admin_student_summary(user_id: int):
        student = db.session.get(User, user_id)
        if not student or student.role != "student":
            abort(404)
        summary = build_analytics_summary(student.id)
        return render_template(
            "analysis/weakness_report.html",
            summary=summary,
            recommendations=get_ordered_recommendations(student.id),
            inspected_student=student,
        )

    # -------------------------------------------------------------------------
    # 15. Profile Settings
    # -------------------------------------------------------------------------
    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        user = get_current_user()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            contact_info = request.form.get("contact_info", "").strip()
            academic_info = _resolve_academic_info(request.form)

            if len(name) < 2 or "@" not in email:
                flash("Please provide a valid name and email address.", "danger")
                return render_template("profile/profile.html")

            if user.role == "student" and email != user.email and not _is_valid_gmail(email):
                flash("Student email updates must use a valid Gmail address (@gmail.com).", "danger")
                return render_template("profile/profile.html")

            conflict = User.query.filter(
                User.email == email, User.id != user.id
            ).first()
            if conflict:
                flash("Another user already uses that email address.", "danger")
                return render_template("profile/profile.html")

            user.name = name
            user.email = email
            user.contact_info = contact_info
            user.academic_info = academic_info
            db.session.commit()
            log_activity(user.id, "Updated profile details.")
            flash("Profile settings updated successfully.", "success")
            return redirect(url_for("profile"))

        return render_template("profile/profile.html")

    @app.route("/profile/change-password", methods=["GET", "POST"])
    @login_required
    def change_password():
        user = get_current_user()
        if request.method == "POST":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm_pw = request.form.get("confirm_password", "")

            if not user.check_password(current_pw):
                flash("Current password is incorrect.", "danger")
                return render_template("profile/change_password.html")
            if len(new_pw) < 6:
                flash("New password must be at least 6 characters.", "danger")
                return render_template("profile/change_password.html")
            if new_pw != confirm_pw:
                flash("New passwords do not match.", "danger")
                return render_template("profile/change_password.html")

            user.set_password(new_pw)
            db.session.commit()
            log_activity(user.id, "Changed account password.")
            flash("Password updated successfully.", "success")
            return redirect(url_for("profile"))

        return render_template("profile/change_password.html")

    # Initialize DB & seed demo data on startup (skipped during isolated unit tests)
    with app.app_context():
        db.create_all()
        if not app.config.get("TESTING"):
            seed_demo_data()

    return app


if __name__ == "__main__":
    application = create_app()
    application.run(host="127.0.0.1", port=5000, debug=True)
