"""SQLAlchemy database models for AI Study Weakness Analyser."""

from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utc_now():
    """Return current UTC timestamp without tzinfo for consistent SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    """Application user supporting Admin and Student roles."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="student")
    contact_info = db.Column(db.String(120), nullable=True, default="")
    academic_info = db.Column(db.String(200), nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    status = db.Column(db.String(20), nullable=False, default="active")

    # Relationships
    subjects = db.relationship(
        "Subject", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    assessments = db.relationship(
        "Assessment", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    analyses = db.relationship(
        "Analysis", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    recommendations = db.relationship(
        "Recommendation", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    study_plans = db.relationship(
        "StudyPlan", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    study_progress = db.relationship(
        "StudyProgress", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    notifications = db.relationship(
        "Notification", back_populates="user", cascade="all, delete-orphan", lazy=True
    )
    activity_logs = db.relationship(
        "ActivityLog", back_populates="user", cascade="all, delete-orphan", lazy=True
    )

    def set_password(self, password: str) -> None:
        """Hash and store a plaintext password securely."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        """Verify a plaintext password against the stored hash."""
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self) -> bool:
        """Return True if the user holds the admin role."""
        return self.role == "admin"

    @property
    def is_active(self) -> bool:
        """Return True if the account status is active."""
        return self.status == "active"

    def __repr__(self) -> str:
        return f"<User {self.email} ({self.role})>"


class Subject(db.Model):
    """Academic subject belonging to a student."""

    __tablename__ = "subjects"

    id = db.Column(db.Integer, primary_key=True)
    subject_name = db.Column(db.String(120), nullable=False)
    subject_code = db.Column(db.String(30), nullable=False)
    description = db.Column(db.Text, nullable=True, default="")
    semester = db.Column(db.String(40), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)

    __table_args__ = (
        db.UniqueConstraint("user_id", "subject_code", name="uq_user_subject_code"),
    )

    user = db.relationship("User", back_populates="subjects")
    topics = db.relationship(
        "Topic", back_populates="subject", cascade="all, delete-orphan", lazy=True
    )
    assessments = db.relationship(
        "Assessment", back_populates="subject", cascade="all, delete-orphan", lazy=True
    )
    analyses = db.relationship(
        "Analysis", back_populates="subject", cascade="all, delete-orphan", lazy=True
    )

    def __repr__(self) -> str:
        return f"<Subject {self.subject_code}: {self.subject_name}>"


class Topic(db.Model):
    """Study topic under a specific subject."""

    __tablename__ = "topics"

    id = db.Column(db.Integer, primary_key=True)
    topic_name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=True, default="")
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id"), nullable=False, index=True
    )

    subject = db.relationship("Subject", back_populates="topics")
    assessments = db.relationship(
        "Assessment", back_populates="topic", cascade="all, delete-orphan", lazy=True
    )
    analyses = db.relationship(
        "Analysis", back_populates="topic", cascade="all, delete-orphan", lazy=True
    )
    recommendations = db.relationship(
        "Recommendation", back_populates="topic", cascade="all, delete-orphan", lazy=True
    )
    study_plans = db.relationship(
        "StudyPlan", back_populates="topic", cascade="all, delete-orphan", lazy=True
    )
    study_progress = db.relationship(
        "StudyProgress", back_populates="topic", cascade="all, delete-orphan", lazy=True
    )

    def __repr__(self) -> str:
        return f"<Topic {self.topic_name}>"


class Assessment(db.Model):
    """Student assessment score linked to a subject and topic."""

    __tablename__ = "assessments"

    id = db.Column(db.Integer, primary_key=True)
    assessment_name = db.Column(db.String(150), nullable=False)
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id"), nullable=False, index=True
    )
    topic_id = db.Column(
        db.Integer, db.ForeignKey("topics.id"), nullable=False, index=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    marks_obtained = db.Column(db.Float, nullable=False)
    total_marks = db.Column(db.Float, nullable=False)
    percentage = db.Column(db.Float, nullable=False)
    assessment_date = db.Column(db.Date, nullable=False)
    remarks = db.Column(db.Text, nullable=True, default="")

    __table_args__ = (
        db.CheckConstraint("marks_obtained >= 0", name="ck_marks_non_negative"),
        db.CheckConstraint("total_marks > 0", name="ck_total_marks_positive"),
        db.CheckConstraint(
            "marks_obtained <= total_marks", name="ck_marks_le_total"
        ),
    )

    user = db.relationship("User", back_populates="assessments")
    subject = db.relationship("Subject", back_populates="assessments")
    topic = db.relationship("Topic", back_populates="assessments")

    @staticmethod
    def compute_percentage(marks_obtained: float, total_marks: float) -> float:
        """Calculate rounded percentage safely."""
        if total_marks <= 0:
            raise ValueError("Maximum marks must be greater than zero.")
        if marks_obtained < 0:
            raise ValueError("Marks obtained cannot be negative.")
        if marks_obtained > total_marks:
            raise ValueError("Marks obtained cannot exceed maximum marks.")
        return round((marks_obtained / total_marks) * 100.0, 2)

    def __repr__(self) -> str:
        return f"<Assessment {self.assessment_name}: {self.percentage}%>"


class Analysis(db.Model):
    """Aggregated topic performance and weakness classification per student."""

    __tablename__ = "analysis"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id"), nullable=False, index=True
    )
    topic_id = db.Column(
        db.Integer, db.ForeignKey("topics.id"), nullable=False, index=True
    )
    average_percentage = db.Column(db.Float, nullable=False)
    performance_status = db.Column(db.String(20), nullable=False)
    weakness_level = db.Column(db.String(20), nullable=False)
    analysed_at = db.Column(
        db.DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        db.UniqueConstraint("user_id", "topic_id", name="uq_analysis_user_topic"),
    )

    user = db.relationship("User", back_populates="analyses")
    subject = db.relationship("Subject", back_populates="analyses")
    topic = db.relationship("Topic", back_populates="analyses")

    def __repr__(self) -> str:
        return (
            f"<Analysis topic={self.topic_id} avg={self.average_percentage}% "
            f"status={self.performance_status}>"
        )


class Recommendation(db.Model):
    """Personalized study recommendation targeting a topic."""

    __tablename__ = "recommendations"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    topic_id = db.Column(
        db.Integer, db.ForeignKey("topics.id"), nullable=False, index=True
    )
    recommendation_text = db.Column(db.Text, nullable=False)
    priority = db.Column(db.String(20), nullable=False, default="Medium")
    status = db.Column(db.String(20), nullable=False, default="Pending")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    user = db.relationship("User", back_populates="recommendations")
    topic = db.relationship("Topic", back_populates="recommendations")

    def __repr__(self) -> str:
        return f"<Recommendation {self.priority} ({self.status})>"


class StudyPlan(db.Model):
    """Scheduled study session for a topic."""

    __tablename__ = "study_plans"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    topic_id = db.Column(
        db.Integer, db.ForeignKey("topics.id"), nullable=False, index=True
    )
    study_date = db.Column(db.Date, nullable=False)
    duration = db.Column(db.Integer, nullable=False)  # minutes
    task_description = db.Column(db.Text, nullable=False)
    completion_status = db.Column(db.String(20), nullable=False, default="Pending")

    __table_args__ = (
        db.CheckConstraint("duration > 0", name="ck_study_duration_positive"),
    )

    user = db.relationship("User", back_populates="study_plans")
    topic = db.relationship("Topic", back_populates="study_plans")

    def __repr__(self) -> str:
        return f"<StudyPlan {self.study_date} ({self.completion_status})>"


class StudyProgress(db.Model):
    """Tracks study completion progress per student and topic."""

    __tablename__ = "study_progress"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    topic_id = db.Column(
        db.Integer, db.ForeignKey("topics.id"), nullable=False, index=True
    )
    progress_percentage = db.Column(db.Float, nullable=False, default=0.0)
    last_updated = db.Column(
        db.DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (
        db.UniqueConstraint("user_id", "topic_id", name="uq_progress_user_topic"),
    )

    user = db.relationship("User", back_populates="study_progress")
    topic = db.relationship("Topic", back_populates="study_progress")

    def __repr__(self) -> str:
        return f"<StudyProgress topic={self.topic_id} {self.progress_percentage}%>"


class Notification(db.Model):
    """In-app notifications and reminders for students and admins."""

    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    notification_type = db.Column(db.String(40), nullable=False, default="system")
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    user = db.relationship("User", back_populates="notifications")

    def __repr__(self) -> str:
        return f"<Notification {self.title} read={self.is_read}>"


class ActivityLog(db.Model):
    """Audit trail of important user and system actions."""

    __tablename__ = "activity_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    activity = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    user = db.relationship("User", back_populates="activity_logs")

    def __repr__(self) -> str:
        return f"<ActivityLog user={self.user_id}: {self.activity}>"
