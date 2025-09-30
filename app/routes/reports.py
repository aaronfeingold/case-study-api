"""
Reports routes for admin analytics and custom reports
"""
from flask import Blueprint, jsonify, request, send_file, current_app
from app import db
from app.models.report import Report, SavedReportTemplate
from app.models.user import User
from app.utils.auth import require_auth, admin_required, get_current_user
from sqlalchemy import func
from datetime import datetime, timedelta
from pathlib import Path
import os

reports_bp = Blueprint('reports', __name__)


@reports_bp.route('/', methods=['GET'])
@require_auth
@admin_required
def list_reports():
    """List all reports with pagination and filtering"""
    try:
        current_user = get_current_user()

        page = request.args.get('page', 1, type=int)
        per_page = min(request.args.get('per_page', 20, type=int), 100)
        report_type = request.args.get('type')
        status = request.args.get('status')
        user_id = request.args.get('user_id')

        # Build query
        query = Report.query

        # Apply filters
        if report_type:
            query = query.filter(Report.report_type == report_type)
        if status:
            query = query.filter(Report.status == status)
        if user_id:
            query = query.filter(Report.user_id == user_id)

        # Get paginated results
        reports = query.order_by(Report.created_at.desc()).paginate(
            page=page, per_page=per_page, error_out=False
        )

        # Get statistics
        stats = db.session.query(
            Report.status,
            func.count(Report.id).label('count')
        ).group_by(Report.status).all()

        return jsonify({
            'reports': [report.to_dict() for report in reports.items],
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': reports.total,
                'pages': reports.pages,
                'has_next': reports.has_next,
                'has_prev': reports.has_prev
            },
            'statistics': {
                'status_breakdown': {status: count for status, count in stats}
            }
        })

    except Exception as e:
        current_app.logger.error(f"Error listing reports: {str(e)}")
        return jsonify({'error': 'Failed to list reports'}), 500


@reports_bp.route('/generate', methods=['POST'])
@require_auth
@admin_required
def generate_report():
    """Queue a new report generation job"""
    try:
        current_user = get_current_user()

        data = request.get_json()

        # Validate required fields
        if not data.get('report_type'):
            return jsonify({'error': 'report_type is required'}), 400
        if not data.get('title'):
            return jsonify({'error': 'title is required'}), 400

        # Create report record
        report = Report(
            user_id=current_user.id,
            title=data['title'],
            description=data.get('description'),
            report_type=data['report_type'],
            status='pending',
            parameters=data.get('parameters', {}),
            template_id=data.get('template_id'),
            file_format=data.get('file_format', 'png')
        )

        db.session.add(report)
        db.session.commit()

        # Queue background task
        try:
            from app.tasks.report_tasks import generate_report_task
            generate_report_task.delay(str(report.id))
        except ImportError:
            # If Celery not available, generate synchronously
            current_app.logger.warning("Celery not available, generating report synchronously")
            from app.services.report_service import ReportService
            service = ReportService(db.session)

            report.status = 'processing'
            db.session.commit()

            try:
                if report.report_type == 'financial':
                    result = service.generate_financial_report(report.parameters)
                elif report.report_type == 'sales':
                    result = service.generate_sales_report(report.parameters)
                else:
                    result = {'error': 'Unknown report type'}

                if 'error' in result:
                    report.status = 'failed'
                    report.error_message = result['error']
                else:
                    report.status = 'completed'
                    report.file_path = result['file_path']
                    report.file_format = result['file_format']
                    report.generated_at = datetime.utcnow()
                    if 'metrics' in result:
                        report.parameters['result_metrics'] = result['metrics']

                db.session.commit()
            except Exception as e:
                report.status = 'failed'
                report.error_message = str(e)
                db.session.commit()
                raise

        return jsonify({
            'message': 'Report generation queued',
            'report_id': str(report.id),
            'status': report.status
        }), 202

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error generating report: {str(e)}")
        return jsonify({'error': 'Failed to generate report'}), 500


@reports_bp.route('/<report_id>', methods=['GET'])
@require_auth
@admin_required
def get_report(report_id):
    """Get report details and metadata"""
    try:
        pass

        report = Report.query.get_or_404(report_id)

        return jsonify({
            'report': report.to_dict()
        })

    except Exception as e:
        current_app.logger.error(f"Error fetching report: {str(e)}")
        return jsonify({'error': 'Failed to fetch report'}), 500


@reports_bp.route('/<report_id>/download', methods=['GET'])
@require_auth
@admin_required
def download_report(report_id):
    """Download generated report file"""
    try:
        pass

        report = Report.query.get_or_404(report_id)

        if report.status != 'completed':
            return jsonify({'error': 'Report not ready for download'}), 400

        if not report.file_path or not Path(report.file_path).exists():
            return jsonify({'error': 'Report file not found'}), 404

        return send_file(
            report.file_path,
            as_attachment=True,
            download_name=f"{report.title}_{report.created_at.strftime('%Y%m%d')}.{report.file_format}"
        )

    except Exception as e:
        current_app.logger.error(f"Error downloading report: {str(e)}")
        return jsonify({'error': 'Failed to download report'}), 500


@reports_bp.route('/<report_id>', methods=['DELETE'])
@require_auth
@admin_required
def delete_report(report_id):
    """Delete a report"""
    try:
        pass

        report = Report.query.get_or_404(report_id)

        # Delete file if exists
        if report.file_path and Path(report.file_path).exists():
            try:
                os.remove(report.file_path)
            except Exception as e:
                current_app.logger.warning(f"Failed to delete report file: {str(e)}")

        db.session.delete(report)
        db.session.commit()

        return jsonify({'message': 'Report deleted successfully'})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting report: {str(e)}")
        return jsonify({'error': 'Failed to delete report'}), 500


# ========================================
# REPORT TEMPLATES
# ========================================

@reports_bp.route('/templates', methods=['GET'])
@require_auth
@admin_required
def list_templates():
    """List saved report templates"""
    try:
        current_user = get_current_user()

        page = request.args.get('page', 1, type=int)
        per_page = min(request.args.get('per_page', 20, type=int), 100)

        # Build query (show user's templates + public templates)
        query = SavedReportTemplate.query.filter(
            db.or_(
                SavedReportTemplate.user_id == current_user.id,
                SavedReportTemplate.is_public == 'public'
            )
        )

        templates = query.order_by(SavedReportTemplate.created_at.desc()).paginate(
            page=page, per_page=per_page, error_out=False
        )

        return jsonify({
            'templates': [template.to_dict() for template in templates.items],
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': templates.total,
                'pages': templates.pages
            }
        })

    except Exception as e:
        current_app.logger.error(f"Error listing templates: {str(e)}")
        return jsonify({'error': 'Failed to list templates'}), 500


@reports_bp.route('/templates', methods=['POST'])
@require_auth
@admin_required
def create_template():
    """Create a new report template"""
    try:
        current_user = get_current_user()

        data = request.get_json()

        # Validate required fields
        if not data.get('name'):
            return jsonify({'error': 'name is required'}), 400
        if not data.get('report_type'):
            return jsonify({'error': 'report_type is required'}), 400
        if not data.get('parameters'):
            return jsonify({'error': 'parameters are required'}), 400

        template = SavedReportTemplate(
            user_id=current_user.id,
            name=data['name'],
            description=data.get('description'),
            report_type=data['report_type'],
            parameters=data['parameters'],
            is_public=data.get('is_public', 'private')
        )

        db.session.add(template)
        db.session.commit()

        return jsonify({
            'message': 'Template created successfully',
            'template': template.to_dict()
        }), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error creating template: {str(e)}")
        return jsonify({'error': 'Failed to create template'}), 500


@reports_bp.route('/templates/<template_id>', methods=['GET'])
@require_auth
@admin_required
def get_template(template_id):
    """Get template details"""
    try:
        pass

        template = SavedReportTemplate.query.get_or_404(template_id)

        return jsonify({
            'template': template.to_dict()
        })

    except Exception as e:
        current_app.logger.error(f"Error fetching template: {str(e)}")
        return jsonify({'error': 'Failed to fetch template'}), 500


@reports_bp.route('/templates/<template_id>', methods=['PUT'])
@require_auth
@admin_required
def update_template(template_id):
    """Update a report template"""
    try:
        current_user = get_current_user()

        template = SavedReportTemplate.query.get_or_404(template_id)

        # Check ownership
        if template.user_id != current_user.id:
            return jsonify({'error': 'Not authorized to update this template'}), 403

        data = request.get_json()

        if 'name' in data:
            template.name = data['name']
        if 'description' in data:
            template.description = data['description']
        if 'parameters' in data:
            template.parameters = data['parameters']
        if 'is_public' in data:
            template.is_public = data['is_public']

        db.session.commit()

        return jsonify({
            'message': 'Template updated successfully',
            'template': template.to_dict()
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating template: {str(e)}")
        return jsonify({'error': 'Failed to update template'}), 500


@reports_bp.route('/templates/<template_id>', methods=['DELETE'])
@require_auth
@admin_required
def delete_template(template_id):
    """Delete a report template"""
    try:
        current_user = get_current_user()

        template = SavedReportTemplate.query.get_or_404(template_id)

        # Check ownership
        if template.user_id != current_user.id:
            return jsonify({'error': 'Not authorized to delete this template'}), 403

        db.session.delete(template)
        db.session.commit()

        return jsonify({'message': 'Template deleted successfully'})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting template: {str(e)}")
        return jsonify({'error': 'Failed to delete template'}), 500
