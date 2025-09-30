"""
Report generation service - ports logic from discovery scripts to work with SQL database
"""
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import seaborn as sns
from pathlib import Path
from datetime import datetime, timedelta
from matplotlib.ticker import FuncFormatter
from sqlalchemy import func, extract
from decimal import Decimal
import warnings
warnings.filterwarnings('ignore')


def currency_formatter(x, p):
    """Format numbers as currency"""
    if abs(x) >= 1e6:
        return f'${x/1e6:.1f}M'
    elif abs(x) >= 1e3:
        return f'${x/1e3:.0f}K'
    else:
        return f'${x:.0f}'


class ReportService:
    """Service for generating various admin reports"""

    def __init__(self, db_session, output_dir='/tmp/reports'):
        self.db = db_session
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(exist_ok=True, parents=True)

    def generate_financial_report(self, params):
        """
        Generate financial analysis report (profit margins, cost vs price, break-even)

        Args:
            params: dict with date_range, category_filter, etc.

        Returns:
            dict with file_path, metrics, etc.
        """
        from app.models import Invoice, InvoiceLineItem, Product, ProductCategory, ProductSubCategory

        # Build query with filters
        query = self.db.query(
            InvoiceLineItem.quantity,
            InvoiceLineItem.unit_price,
            InvoiceLineItem.line_total,
            Product.name.label('product_name'),
            Product.standard_cost,
            Product.list_price,
            ProductCategory.name.label('category_name'),
            Invoice.invoice_date
        ).join(
            Invoice, InvoiceLineItem.invoice_id == Invoice.id
        ).join(
            Product, InvoiceLineItem.product_id == Product.id
        ).join(
            ProductSubCategory, Product.subcategory_id == ProductSubCategory.subcategory_id
        ).join(
            ProductCategory, ProductSubCategory.category_id == ProductCategory.category_id
        )

        # Apply date filter
        if params.get('start_date'):
            query = query.filter(Invoice.invoice_date >= params['start_date'])
        if params.get('end_date'):
            query = query.filter(Invoice.invoice_date <= params['end_date'])

        # Apply category filter
        if params.get('category_ids'):
            query = query.filter(ProductCategory.category_id.in_(params['category_ids']))

        # Execute query and convert to DataFrame
        df = pd.read_sql(query.statement, self.db.bind)

        if df.empty:
            return {'error': 'No data found for the specified filters'}

        # Calculate profit metrics
        df['revenue'] = df['line_total']
        df['cost'] = df['quantity'] * df['standard_cost']
        df['profit'] = df['revenue'] - df['cost']
        df['profit_margin_pct'] = (df['profit'] / df['revenue']) * 100

        # Create visualizations
        fig, axes = plt.subplots(2, 2, figsize=(20, 16))
        fig.suptitle('Financial Performance Analysis', fontsize=20, fontweight='bold')

        # 1. Profit margin by category
        category_margins = df.groupby('category_name').agg({
            'profit_margin_pct': 'mean',
            'revenue': 'sum',
            'profit': 'sum'
        }).sort_values('profit_margin_pct', ascending=True)

        ax1 = axes[0, 0]
        bars = ax1.barh(category_margins.index, category_margins['profit_margin_pct'],
                        color=['#E74C3C' if x < 20 else '#F39C12' if x < 40 else '#27AE60'
                              for x in category_margins['profit_margin_pct']])
        ax1.set_title('Profit Margin % by Category', fontsize=14, fontweight='bold')
        ax1.set_xlabel('Profit Margin (%)', fontsize=12)

        # 2. Cost vs Price scatter
        ax2 = axes[0, 1]
        product_summary = df.groupby('product_name').agg({
            'standard_cost': 'mean',
            'unit_price': 'mean',
            'quantity': 'sum',
            'profit': 'sum'
        }).reset_index()

        scatter = ax2.scatter(product_summary['standard_cost'], product_summary['unit_price'],
                             s=product_summary['quantity']/10, alpha=0.6,
                             c=product_summary['profit'], cmap='RdYlGn')
        max_val = max(product_summary['unit_price'].max(), product_summary['standard_cost'].max())
        ax2.plot([0, max_val], [0, max_val], 'r--', linewidth=2, label='Break-Even Line', alpha=0.8)
        ax2.set_title('Cost vs Selling Price (Size = Volume)', fontsize=14, fontweight='bold')
        ax2.set_xlabel('Standard Cost ($)', fontsize=12)
        ax2.set_ylabel('Selling Price ($)', fontsize=12)
        ax2.legend()

        # 3. Revenue vs Profit over time
        if 'invoice_date' in df.columns:
            df['month'] = pd.to_datetime(df['invoice_date']).dt.to_period('M')
            monthly = df.groupby('month').agg({
                'revenue': 'sum',
                'profit': 'sum'
            })
            monthly.index = monthly.index.to_timestamp()

            ax3 = axes[1, 0]
            ax3.plot(monthly.index, monthly['revenue'], marker='o', linewidth=3, label='Revenue')
            ax3.plot(monthly.index, monthly['profit'], marker='s', linewidth=3, label='Profit')
            ax3.set_title('Revenue & Profit Trends', fontsize=14, fontweight='bold')
            ax3.set_xlabel('Month', fontsize=12)
            ax3.set_ylabel('Amount ($)', fontsize=12)
            ax3.yaxis.set_major_formatter(FuncFormatter(currency_formatter))
            ax3.legend()
            ax3.grid(True, alpha=0.3)

        # 4. Top products by profit
        ax4 = axes[1, 1]
        top_products = df.groupby('product_name')['profit'].sum().nlargest(10)
        ax4.barh(range(len(top_products)), top_products.values, color='#3498DB')
        ax4.set_yticks(range(len(top_products)))
        ax4.set_yticklabels([name[:30] + '...' if len(name) > 30 else name for name in top_products.index])
        ax4.set_title('Top 10 Products by Profit', fontsize=14, fontweight='bold')
        ax4.set_xlabel('Total Profit ($)', fontsize=12)
        ax4.xaxis.set_major_formatter(FuncFormatter(currency_formatter))

        plt.tight_layout()

        # Save report
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f'financial_report_{timestamp}.png'
        file_path = self.output_dir / filename
        plt.savefig(file_path, dpi=300, bbox_inches='tight')
        plt.close()

        # Calculate summary metrics
        total_revenue = float(df['revenue'].sum())
        total_cost = float(df['cost'].sum())
        total_profit = float(df['profit'].sum())
        overall_margin = (total_profit / total_revenue * 100) if total_revenue > 0 else 0

        return {
            'file_path': str(file_path),
            'file_format': 'png',
            'metrics': {
                'total_revenue': total_revenue,
                'total_cost': total_cost,
                'total_profit': total_profit,
                'overall_margin_pct': overall_margin,
                'num_transactions': len(df),
                'avg_profit_margin': float(df['profit_margin_pct'].mean())
            }
        }

    def generate_sales_report(self, params):
        """
        Generate sales performance report (by territory, salesperson, product)

        Args:
            params: dict with date_range, territory_filter, etc.

        Returns:
            dict with file_path, metrics, etc.
        """
        from app.models import Invoice, InvoiceLineItem, SalesTerritory, Salesperson

        # Build query
        query = self.db.query(
            Invoice.invoice_date,
            Invoice.total_amount,
            SalesTerritory.name.label('territory_name'),
            Salesperson.name.label('salesperson_name')
        ).outerjoin(
            SalesTerritory, Invoice.territory_id == SalesTerritory.territory_id
        ).outerjoin(
            Salesperson, Invoice.salesperson_id == Salesperson.id
        )

        # Apply filters
        if params.get('start_date'):
            query = query.filter(Invoice.invoice_date >= params['start_date'])
        if params.get('end_date'):
            query = query.filter(Invoice.invoice_date <= params['end_date'])
        if params.get('territory_ids'):
            query = query.filter(SalesTerritory.territory_id.in_(params['territory_ids']))

        # Execute and convert to DataFrame
        df = pd.read_sql(query.statement, self.db.bind)

        if df.empty:
            return {'error': 'No data found for the specified filters'}

        # Create visualizations
        fig, axes = plt.subplots(2, 2, figsize=(20, 16))
        fig.suptitle('Sales Performance Analysis', fontsize=20, fontweight='bold')

        # 1. Sales by territory
        ax1 = axes[0, 0]
        territory_sales = df.groupby('territory_name')['total_amount'].sum().sort_values(ascending=False)
        bars = ax1.bar(range(len(territory_sales)), territory_sales.values, color='#3498DB')
        ax1.set_xticks(range(len(territory_sales)))
        ax1.set_xticklabels(territory_sales.index, rotation=45, ha='right')
        ax1.set_title('Sales by Territory', fontsize=14, fontweight='bold')
        ax1.set_ylabel('Total Sales ($)', fontsize=12)
        ax1.yaxis.set_major_formatter(FuncFormatter(currency_formatter))

        # 2. Top salespeople
        ax2 = axes[0, 1]
        salesperson_sales = df.groupby('salesperson_name')['total_amount'].sum().nlargest(10)
        ax2.barh(range(len(salesperson_sales)), salesperson_sales.values, color='#2ECC71')
        ax2.set_yticks(range(len(salesperson_sales)))
        ax2.set_yticklabels(salesperson_sales.index)
        ax2.set_title('Top 10 Salespeople', fontsize=14, fontweight='bold')
        ax2.set_xlabel('Total Sales ($)', fontsize=12)
        ax2.xaxis.set_major_formatter(FuncFormatter(currency_formatter))

        # 3. Sales trend over time
        ax3 = axes[1, 0]
        df['month'] = pd.to_datetime(df['invoice_date']).dt.to_period('M')
        monthly_sales = df.groupby('month')['total_amount'].sum()
        monthly_sales.index = monthly_sales.index.to_timestamp()
        ax3.plot(monthly_sales.index, monthly_sales.values, marker='o', linewidth=3, color='#E74C3C')
        ax3.set_title('Sales Trend Over Time', fontsize=14, fontweight='bold')
        ax3.set_xlabel('Month', fontsize=12)
        ax3.set_ylabel('Total Sales ($)', fontsize=12)
        ax3.yaxis.set_major_formatter(FuncFormatter(currency_formatter))
        ax3.grid(True, alpha=0.3)

        # 4. Sales distribution
        ax4 = axes[1, 1]
        ax4.hist(df['total_amount'], bins=50, color='#9B59B6', alpha=0.7)
        ax4.set_title('Sales Distribution', fontsize=14, fontweight='bold')
        ax4.set_xlabel('Invoice Amount ($)', fontsize=12)
        ax4.set_ylabel('Frequency', fontsize=12)
        ax4.xaxis.set_major_formatter(FuncFormatter(currency_formatter))

        plt.tight_layout()

        # Save report
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f'sales_report_{timestamp}.png'
        file_path = self.output_dir / filename
        plt.savefig(file_path, dpi=300, bbox_inches='tight')
        plt.close()

        # Calculate summary metrics
        total_sales = float(df['total_amount'].sum())
        avg_invoice = float(df['total_amount'].mean())
        num_invoices = len(df)

        return {
            'file_path': str(file_path),
            'file_format': 'png',
            'metrics': {
                'total_sales': total_sales,
                'num_invoices': num_invoices,
                'avg_invoice_value': avg_invoice,
                'num_territories': df['territory_name'].nunique(),
                'num_salespeople': df['salesperson_name'].nunique()
            }
        }

    def generate_custom_report(self, params):
        """
        Generate custom report based on user-defined query and parameters

        Args:
            params: dict with custom query, chart_type, aggregations, etc.

        Returns:
            dict with file_path, metrics, etc.
        """
        # This would execute a custom SQL query and generate visualizations
        # based on the user's specifications
        pass

    def export_to_excel(self, dataframe, filename):
        """Export DataFrame to Excel format"""
        file_path = self.output_dir / filename
        dataframe.to_excel(file_path, index=False)
        return str(file_path)

    def export_to_csv(self, dataframe, filename):
        """Export DataFrame to CSV format"""
        file_path = self.output_dir / filename
        dataframe.to_csv(file_path, index=False)
        return str(file_path)