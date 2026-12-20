"""Customer Relationship Management (CRM) parallel system package."""
from .routes import register_crm
from .service import get_crm_dashboard_summary

__all__ = ['register_crm', 'get_crm_dashboard_summary']
