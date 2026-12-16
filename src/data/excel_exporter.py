"""
Excel Export functionality for acoustic analysis results
"""

import os
import json
from datetime import datetime
from typing import Dict, List, Optional, Any
from dataclasses import dataclass

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.chart import LineChart, Reference
    EXCEL_AVAILABLE = True
except ImportError:
    EXCEL_AVAILABLE = False

from models import get_session, Project, Space, Drawing
from models.hvac import HVACPath, HVACComponent, HVACSegment, HVACReceiverResult
from models.partition import SpacePartition, PartitionType
from calculations import HVACPathCalculator, NCRatingAnalyzer


@dataclass
class ExportOptions:
    """Options for Excel export"""
    include_spaces: bool = True
    include_hvac_paths: bool = True
    include_components: bool = True
    include_rt60_details: bool = True
    include_nc_analysis: bool = True
    include_recommendations: bool = True
    include_charts: bool = True
    leed_format: bool = True  # Export in LEED Acoustic Performance Template format


class ExcelExporter:
    """Excel export functionality for acoustic analysis results"""
    
    def __init__(self):
        """Initialize the Excel exporter"""
        if not EXCEL_AVAILABLE:
            raise ImportError("openpyxl is required for Excel export functionality")
        
        self.hvac_calculator = HVACPathCalculator()
        self.nc_analyzer = NCRatingAnalyzer()
        
        # Styling
        self.header_font = Font(bold=True, size=12, color="FFFFFF")
        self.header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
        self.subheader_font = Font(bold=True, size=11)
        self.subheader_fill = PatternFill(start_color="D9E2F3", end_color="D9E2F3", fill_type="solid")
        self.border = Border(
            left=Side(style='thin'), right=Side(style='thin'),
            top=Side(style='thin'), bottom=Side(style='thin')
        )
    
    def export_project_analysis(self, project_id: int, export_path: str, options: ExportOptions = None) -> bool:
        """
        Export complete project acoustic analysis to Excel
        
        Args:
            project_id: Project ID to export
            export_path: Path for Excel file output
            options: Export options
            
        Returns:
            True if export successful
        """
        if options is None:
            options = ExportOptions()
        
        try:
            # Get project data
            session = get_session()
            project = session.query(Project).filter(Project.id == project_id).first()
            
            if not project:
                session.close()
                raise ValueError(f"Project with ID {project_id} not found")
            
            # Create workbook
            wb = openpyxl.Workbook()
            
            # Remove default sheet
            wb.remove(wb.active)
            
            # Create summary sheet
            self.create_summary_sheet(wb, project, session)
            
            # Create sheets based on options
            if options.include_spaces:
                self.create_spaces_sheet(wb, project, session, options)
                self.create_receiver_history_sheet(wb, project, session)
            
            if options.include_hvac_paths:
                self.create_hvac_paths_sheet(wb, project, session, options)
            
            if options.include_components:
                self.create_components_sheet(wb, project, session)
            
            if options.include_nc_analysis:
                self.create_nc_analysis_sheet(wb, project, session, options)
            
            # Create LEED format sheets if requested
            if options.leed_format:
                self.create_leed_reverberation_time_sheet(wb, project, session)
                self.create_leed_absorptive_materials_sheet(wb, project, session)
                self.create_leed_background_noise_sheet(wb, project, session)
                self.create_leed_sound_transmission_sheet(wb, project, session)
                self.create_leed_wall_ceiling_floor_data_sheet(wb, project, session)
            
            # Save workbook
            wb.save(export_path)
            session.close()
            
            return True
            
        except Exception as e:
            print(f"Error exporting to Excel: {e}")
            if 'session' in locals():
                session.close()
            return False
    
    def create_summary_sheet(self, wb, project, session):
        """Create project summary sheet"""
        ws = wb.create_sheet("Project Summary", 0)
        
        # Project header
        ws['A1'] = "ACOUSTIC ANALYSIS REPORT"
        ws['A1'].font = Font(bold=True, size=16)
        ws.merge_cells('A1:F1')
        
        # Project info
        row = 3
        ws[f'A{row}'] = "Project Information"
        self.apply_header_style(ws, f'A{row}:F{row}')
        
        row += 1
        project_info = [
            ("Project Name", project.name),
            ("Description", project.description or ""),
            ("Created Date", project.created_date.strftime("%Y-%m-%d") if project.created_date else ""),
            ("Export Date", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ]
        
        for label, value in project_info:
            ws[f'A{row}'] = label
            ws[f'B{row}'] = value
            ws[f'A{row}'].font = self.subheader_font
            row += 1
        
        # Project statistics
        row += 1
        ws[f'A{row}'] = "Project Statistics"
        self.apply_header_style(ws, f'A{row}:F{row}')
        
        row += 1
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        hvac_paths = session.query(HVACPath).filter(HVACPath.project_id == project.id).all()
        hvac_components = session.query(HVACComponent).filter(HVACComponent.project_id == project.id).all()
        drawings = session.query(Drawing).filter(Drawing.project_id == project.id).all()
        
        stats = [
            ("Total Spaces", len(spaces)),
            ("Total HVAC Paths", len(hvac_paths)),
            ("Total HVAC Components", len(hvac_components)),
            ("Total Drawings", len(drawings)),
            ("Spaces with RT60 Calculated", len([s for s in spaces if s.calculated_rt60])),
            ("HVAC Paths with Noise Calculated", len([p for p in hvac_paths if p.calculated_noise])),
        ]
        
        for label, value in stats:
            ws[f'A{row}'] = label
            ws[f'B{row}'] = value
            ws[f'A{row}'].font = self.subheader_font
            row += 1
        
        # Performance summary
        if spaces:
            row += 1
            ws[f'A{row}'] = "Performance Summary"
            self.apply_header_style(ws, f'A{row}:F{row}')
            
            row += 1
            # RT60 statistics
            rt60_values = [s.calculated_rt60 for s in spaces if s.calculated_rt60]
            if rt60_values:
                avg_rt60 = sum(rt60_values) / len(rt60_values)
                min_rt60 = min(rt60_values)
                max_rt60 = max(rt60_values)
                
                ws[f'A{row}'] = "Average RT60"
                ws[f'B{row}'] = f"{avg_rt60:.2f} seconds"
                ws[f'A{row}'].font = self.subheader_font
                row += 1
                
                ws[f'A{row}'] = "RT60 Range"
                ws[f'B{row}'] = f"{min_rt60:.2f} - {max_rt60:.2f} seconds"
                ws[f'A{row}'].font = self.subheader_font
                row += 1
            
            # NC rating statistics
            nc_values = [p.calculated_nc for p in hvac_paths if p.calculated_nc]
            if nc_values:
                avg_nc = sum(nc_values) / len(nc_values)
                min_nc = min(nc_values)
                max_nc = max(nc_values)
                
                ws[f'A{row}'] = "Average NC Rating"
                ws[f'B{row}'] = f"NC-{avg_nc:.0f}"
                ws[f'A{row}'].font = self.subheader_font
                row += 1
                
                ws[f'A{row}'] = "NC Range"
                ws[f'B{row}'] = f"NC-{min_nc} to NC-{max_nc}"
                ws[f'A{row}'].font = self.subheader_font
                row += 1

                uncorrected = [p for p in hvac_paths if p.calculated_nc and p.nc_basis != 'Lp']
                if uncorrected:
                    ws[f'A{row}'] = "Paths with uncorrected NC"
                    ws[f'B{row}'] = (f"{len(uncorrected)} of {len(nc_values)}: rated on terminal sound power "
                                     "(receiver room data missing)")
                    ws[f'A{row}'].font = self.subheader_font
                    row += 1
        
        # Auto-size columns
        self.auto_size_columns(ws)
    
    def create_spaces_sheet(self, wb, project, session, options):
        """Create spaces analysis sheet"""
        ws = wb.create_sheet("Spaces Analysis")
        
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        if not spaces:
            ws['A1'] = "No spaces found in project"
            return
        
        # Headers
        headers = [
            "Space Name", "Description", "Floor Area (sf)", "Ceiling Height (ft)",
            "Volume (cf)", "Wall Area (sf)", "Target RT60 (s)", "Calculated RT60 (s)",
            "Latest Receiver NC", "Latest Receiver dB(A)",
            "Ceiling Material", "Wall Material", "Floor Material"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Data rows
        for space in spaces:
            row += 1
            latest_rec = space.get_latest_receiver_result() if hasattr(space, 'get_latest_receiver_result') else None
            latest_nc = getattr(latest_rec, 'nc_rating', None)
            latest_dba = getattr(latest_rec, 'total_dba', None)
            data = [
                space.name,
                space.description or "",
                space.floor_area or 0,
                space.ceiling_height or 0,
                space.volume or 0,
                space.wall_area or 0,
                space.target_rt60 or 0,
                space.calculated_rt60 or 0,
                (int(latest_nc) if latest_nc is not None else None),
                (float(latest_dba) if latest_dba is not None else None),
                space.get_primary_ceiling_material() or "",
                space.get_primary_wall_material() or "",
                space.get_primary_floor_material() or ""
            ]
            
            for col, value in enumerate(data, 1):
                ws.cell(row=row, column=col, value=value)
                if col > 2 and isinstance(value, (int, float)):
                    ws.cell(row=row, column=col).number_format = '0.00'
        
        # RT60 compliance analysis
        if options.include_rt60_details:
            row += 3
            ws[f'A{row}'] = "RT60 Compliance Analysis"
            self.apply_header_style(ws, f'A{row}:D{row}')
            
            row += 1
            compliance_headers = ["Space Name", "Target RT60", "Calculated RT60", "Status"]
            for col, header in enumerate(compliance_headers, 1):
                ws.cell(row=row, column=col, value=header)
                self.apply_subheader_style(ws, f'{get_column_letter(col)}{row}')
            
            for space in spaces:
                if space.calculated_rt60 and space.target_rt60:
                    row += 1
                    difference = abs(space.calculated_rt60 - space.target_rt60)
                    tolerance = space.target_rt60 * 0.1  # 10% tolerance
                    
                    status = "Within Tolerance" if difference <= tolerance else "Outside Tolerance"
                    
                    data = [space.name, space.target_rt60, space.calculated_rt60, status]
                    for col, value in enumerate(data, 1):
                        cell = ws.cell(row=row, column=col, value=value)
                        if col == 4 and status == "Outside Tolerance":
                            cell.fill = PatternFill(start_color="FFCCCC", end_color="FFCCCC", fill_type="solid")
        
        self.auto_size_columns(ws)

    def create_receiver_history_sheet(self, wb, project, session):
        """Create sheet listing all saved receiver calculations for each space."""
        ws = wb.create_sheet("Receiver Noise History")
        headers = [
            "Space", "Date", "dB(A)", "NC", "Target", "Meets",
            "63", "125", "250", "500", "1000", "2000", "4000",
        ]
        for col, header in enumerate(headers, 1):
            ws.cell(row=1, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}1')

        row = 2
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        for space in spaces:
            recs = (
                session.query(HVACReceiverResult)
                .filter(HVACReceiverResult.space_id == space.id)
                .order_by(HVACReceiverResult.calculation_date.desc())
                .all()
            )
            for rec in recs:
                data = [
                    space.name,
                    rec.calculation_date.strftime("%Y-%m-%d %H:%M") if rec.calculation_date else "",
                    float(rec.total_dba or 0.0),
                    int(rec.nc_rating or 0),
                    int(rec.target_nc or 0),
                    "Yes" if rec.meets_target else "No",
                    float(rec.lp_63 or 0.0),
                    float(rec.lp_125 or 0.0),
                    float(rec.lp_250 or 0.0),
                    float(rec.lp_500 or 0.0),
                    float(rec.lp_1000 or 0.0),
                    float(rec.lp_2000 or 0.0),
                    float(rec.lp_4000 or 0.0),
                ]
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)
                row += 1

        self.auto_size_columns(ws)
    
    def create_hvac_paths_sheet(self, wb, project, session, options):
        """Create HVAC paths analysis sheet"""
        ws = wb.create_sheet("HVAC Paths")
        
        hvac_paths = session.query(HVACPath).filter(HVACPath.project_id == project.id).all()
        
        if not hvac_paths:
            ws['A1'] = "No HVAC paths found in project"
            return
        
        # Headers
        headers = [
            "Path Name", "Path Type", "Description", "Target Space",
            "Calculated Noise (dBA)", "NC Rating", "Segment Count",
            "Total Length (ft)", "Created Date", "Noise / NC Basis"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Data rows
        for path in hvac_paths:
            row += 1
            total_length = sum(seg.length or 0 for seg in path.segments)
            
            data = [
                path.name,
                path.path_type or "supply",
                path.description or "",
                path.target_space.name if path.target_space else "",
                path.calculated_noise or 0,
                path.calculated_nc or 0,
                len(path.segments),
                total_length,
                path.created_date.strftime("%Y-%m-%d") if path.created_date else "",
                "Room Lp" if path.nc_basis == 'Lp' else "Terminal Lw (uncorrected)",
            ]
            
            for col, value in enumerate(data, 1):
                cell = ws.cell(row=row, column=col, value=value)
                if col in [5, 6, 7, 8] and isinstance(value, (int, float)):
                    cell.number_format = '0.00' if col == 8 else '0'
                
                # Highlight high NC ratings
                if col == 6 and isinstance(value, (int, float)) and value > 45:
                    cell.fill = PatternFill(start_color="FFCCCC", end_color="FFCCCC", fill_type="solid")
        
        # Detailed segment analysis
        if options.include_nc_analysis:
            row += 3
            ws[f'A{row}'] = "Detailed Path Analysis"
            self.apply_header_style(ws, f'A{row}:I{row}')
            
            row += 1
            segment_headers = [
                "Path Name", "Segment #", "Length (ft)", "Duct Size",
                "Duct Type", "Distance Loss (dB)", "Duct Loss (dB)",
                "Fitting Additions (dB)", "Noise After (dB)"
            ]
            
            for col, header in enumerate(segment_headers, 1):
                ws.cell(row=row, column=col, value=header)
                self.apply_subheader_style(ws, f'{get_column_letter(col)}{row}')
            
            # Calculate detailed results for each path
            for path in hvac_paths:
                if path.segments:
                    result = self.hvac_calculator.calculate_path_noise(path.id)
                    
                    for i, segment_result in enumerate(result.segment_results):
                        row += 1
                        segment = path.segments[i] if i < len(path.segments) else None
                        
                        duct_size = ""
                        if segment and segment.duct_width and segment.duct_height:
                            duct_size = f"{segment.duct_width}x{segment.duct_height}"
                        
                        data = [
                            path.name,
                            segment_result.get('segment_number', i+1),
                            segment_result.get('length', 0),
                            duct_size,
                            segment.duct_type if segment else "sheet_metal",
                            segment_result.get('distance_loss', 0),
                            segment_result.get('duct_loss', 0),
                            segment_result.get('fitting_additions', 0),
                            segment_result.get('noise_after', 0)
                        ]
                        
                        for col, value in enumerate(data, 1):
                            cell = ws.cell(row=row, column=col, value=value)
                            if col >= 3 and isinstance(value, (int, float)):
                                cell.number_format = '0.00'
        
        self.auto_size_columns(ws)
    
    def create_components_sheet(self, wb, project, session):
        """Create HVAC components sheet"""
        ws = wb.create_sheet("HVAC Components")
        
        components = session.query(HVACComponent).filter(HVACComponent.project_id == project.id).all()
        
        if not components:
            ws['A1'] = "No HVAC components found in project"
            return
        
        # Headers
        headers = [
            "Component Name", "Type", "Drawing", "X Position", "Y Position",
            "Noise Level (dB)", "Created Date"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Data rows
        for component in components:
            row += 1
            data = [
                component.name,
                component.component_type,
                component.drawing.name if component.drawing else "",
                component.x_position or 0,
                component.y_position or 0,
                component.noise_level or 0,
                component.created_date.strftime("%Y-%m-%d") if component.created_date else ""
            ]
            
            for col, value in enumerate(data, 1):
                cell = ws.cell(row=row, column=col, value=value)
                if col in [4, 5, 6] and isinstance(value, (int, float)):
                    cell.number_format = '0.00'
        
        self.auto_size_columns(ws)
    
    def create_nc_analysis_sheet(self, wb, project, session, options):
        """Create NC analysis and recommendations sheet"""
        ws = wb.create_sheet("NC Analysis")
        
        hvac_paths = session.query(HVACPath).filter(HVACPath.project_id == project.id).all()
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        if not hvac_paths and not spaces:
            ws['A1'] = "No data available for NC analysis"
            return
        
        row = 1
        ws[f'A{row}'] = "NC Rating Analysis Summary"
        self.apply_header_style(ws, f'A{row}:F{row}')
        
        # NC distribution
        row += 2
        nc_headers = ["NC Rating", "Number of Paths", "Percentage", "Typical Applications"]
        for col, header in enumerate(nc_headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_subheader_style(ws, f'{get_column_letter(col)}{row}')
        
        # Count NC ratings
        nc_counts = {}
        total_paths = 0
        for path in hvac_paths:
            if path.calculated_nc:
                nc_rating = int(path.calculated_nc)
                nc_counts[nc_rating] = nc_counts.get(nc_rating, 0) + 1
                total_paths += 1
        
        # NC descriptions
        nc_descriptions = {
            20: "Executive offices, conference rooms",
            25: "Open offices, classrooms",
            30: "General offices, retail spaces",
            35: "Restaurants, lobbies",
            40: "Cafeterias, gymnasiums",
            45: "Workshops, mechanical rooms",
            50: "Industrial spaces"
        }
        
        uncorrected_count = sum(1 for p in hvac_paths if p.calculated_nc and p.nc_basis != 'Lp')
        if uncorrected_count:
            row += 1
            ws.cell(row=row, column=1, value=(
                f"Note: {uncorrected_count} path(s) are rated on terminal sound power (uncorrected): "
                "set the target space volume and receiver distance to get the room NC"))

        for nc_rating in sorted(nc_counts.keys()):
            row += 1
            count = nc_counts[nc_rating]
            percentage = (count / total_paths) * 100 if total_paths > 0 else 0
            description = nc_descriptions.get(nc_rating, "Unknown application")
            
            data = [f"NC-{nc_rating}", count, f"{percentage:.1f}%", description]
            for col, value in enumerate(data, 1):
                ws.cell(row=row, column=col, value=value)
        
        # Recommendations section
        if options.include_recommendations:
            row += 3
            ws[f'A{row}'] = "Recommendations"
            self.apply_header_style(ws, f'A{row}:F{row}')
            
            row += 1
            rec_headers = ["Path/Space", "Current NC", "Issue", "Recommendation"]
            for col, header in enumerate(rec_headers, 1):
                ws.cell(row=row, column=col, value=header)
                self.apply_subheader_style(ws, f'{get_column_letter(col)}{row}')
            
            # Generate recommendations for high NC paths
            for path in hvac_paths:
                if path.calculated_nc and path.calculated_nc > 35:
                    row += 1
                    issue = f"{path.nc_display()} exceeds typical comfort levels"
                    
                    if path.calculated_nc > 45:
                        recommendation = "Major noise control required - consider equipment replacement and duct silencing"
                    elif path.calculated_nc > 40:
                        recommendation = "Add duct silencers and improve equipment isolation"
                    else:
                        recommendation = "Consider acoustic lining and flexible connections"
                    
                    data = [path.name, path.nc_display(), issue, recommendation]
                    for col, value in enumerate(data, 1):
                        ws.cell(row=row, column=col, value=value)
        
        self.auto_size_columns(ws)
    
    def apply_header_style(self, ws, range_str):
        """Apply header styling to a range"""
        cells = ws[range_str]
        
        # Handle single cell vs range
        if isinstance(cells, tuple):
            # It's a range - iterate over rows and cells
            for row in cells:
                if isinstance(row, tuple):
                    for cell in row:
                        cell.font = self.header_font
                        cell.fill = self.header_fill
                        cell.alignment = Alignment(horizontal='center', vertical='center')
                        cell.border = self.border
                else:
                    # Single row
                    row.font = self.header_font
                    row.fill = self.header_fill
                    row.alignment = Alignment(horizontal='center', vertical='center')
                    row.border = self.border
        else:
            # Single cell
            cells.font = self.header_font
            cells.fill = self.header_fill
            cells.alignment = Alignment(horizontal='center', vertical='center')
            cells.border = self.border
    
    def apply_subheader_style(self, ws, range_str):
        """Apply subheader styling to a range"""
        cells = ws[range_str]
        
        # Handle single cell vs range
        if isinstance(cells, tuple):
            # It's a range - iterate over rows and cells
            for row in cells:
                if isinstance(row, tuple):
                    for cell in row:
                        cell.font = self.subheader_font
                        cell.fill = self.subheader_fill
                        cell.alignment = Alignment(horizontal='center', vertical='center')
                        cell.border = self.border
                else:
                    # Single row
                    row.font = self.subheader_font
                    row.fill = self.subheader_fill
                    row.alignment = Alignment(horizontal='center', vertical='center')
                    row.border = self.border
        else:
            # Single cell
            cells.font = self.subheader_font
            cells.fill = self.subheader_fill
            cells.alignment = Alignment(horizontal='center', vertical='center')
            cells.border = self.border
    
    def auto_size_columns(self, ws):
        """Auto-size all columns in worksheet"""
        for column_cells in ws.columns:
            max_length = 0
            column_letter = get_column_letter(column_cells[0].column)
            
            for cell in column_cells:
                try:
                    if cell.value is not None and len(str(cell.value)) > max_length:
                        max_length = len(str(cell.value))
                except:
                    pass
            
            adjusted_width = min(max_length + 2, 50)  # Cap at 50 characters
            ws.column_dimensions[column_letter].width = adjusted_width
    
    def create_leed_reverberation_time_sheet(self, wb, project, session):
        """Create LEED Reverberation Time sheet"""
        ws = wb.create_sheet("LEED - Reverberation Time")
        
        # Headers matching LEED template
        headers = [
            "Room ID", "Room Name", "Type", "Grouping Type (if applicable)",
            "Required RT (sec)", "Calculated RT (sec)", "Surface Treatments Applied",
            "Source of RT Data", "Notes"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Get spaces data
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        for space in spaces:
            row += 1
            
            # Get surface treatments (materials applied) - use new materials system
            surface_treatments = []
            ceiling_mat = space.get_primary_ceiling_material()
            wall_mat = space.get_primary_wall_material()
            floor_mat = space.get_primary_floor_material()
            if ceiling_mat:
                surface_treatments.append(f"Ceiling: {ceiling_mat}")
            if wall_mat:
                surface_treatments.append(f"Wall: {wall_mat}")
            if floor_mat:
                surface_treatments.append(f"Floor: {floor_mat}")
            
            treatments_text = "; ".join(surface_treatments) if surface_treatments else ""
            
            # Get room type name from the room_type key
            room_type_name = ""
            if space.room_type and space.room_type in ROOM_TYPE_DEFAULTS:
                room_type_name = ROOM_TYPE_DEFAULTS[space.room_type]['name']
            
            data = [
                space.id or "",  # Room ID
                space.name or "",  # Room Name
                room_type_name or "",  # Type
                "",  # Grouping Type (if applicable)
                space.target_rt60 or "",  # Required RT (sec)
                space.calculated_rt60 or "",  # Calculated RT (sec)
                treatments_text,  # Surface Treatments Applied
                "Calculated using Sabine Formula",  # Source of RT Data
                space.description or ""  # Notes
            ]
            
            for col, value in enumerate(data, 1):
                cell = ws.cell(row=row, column=col, value=value)
                if col in [5, 6] and isinstance(value, (int, float)):
                    cell.number_format = '0.00'
        
        self.auto_size_columns(ws)
    
    def create_leed_absorptive_materials_sheet(self, wb, project, session):
        """Create LEED Absorptive Materials sheet"""
        ws = wb.create_sheet("LEED - Absorptive Materials")
        
        # Headers matching LEED template
        headers = [
            "Space ID", "Room Name / Type", "Surface Material ID", "Description of Material",
            "Manufacturer", "Absorption Coefficient (500 Hz)", "Absorption Coefficient (1000 Hz)",
            "Absorption Coefficient (2000 Hz)", "Surface Area (SF)",
            "Material Location (Floor, Ceiling, Wall)",
            "Source of Material Info (e.g. Spec Section, Submittal)", "Notes"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Get spaces data
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        for space in spaces:
            # Get materials using the new system with fallback
            ceiling_mat = space.get_primary_ceiling_material()
            wall_mat = space.get_primary_wall_material()
            floor_mat = space.get_primary_floor_material()

            # Get room type name from the room_type key
            room_type_name = ""
            if space.room_type and space.room_type in ROOM_TYPE_DEFAULTS:
                room_type_name = ROOM_TYPE_DEFAULTS[space.room_type]['name']

            # Add ceiling material if present
            if ceiling_mat:
                row += 1
                data = [
                    space.id or "",
                    f"{space.name} / {room_type_name or 'N/A'}",
                    "",  # Surface Material ID
                    ceiling_mat,
                    "",  # Manufacturer
                    "",  # Absorption Coefficient (500 Hz)
                    "",  # Absorption Coefficient (1000 Hz)
                    "",  # Absorption Coefficient (2000 Hz)
                    space.get_ceiling_area() or 0,
                    "Ceiling",
                    "Materials Database",
                    ""
                ]
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)

            # Add wall material if present
            if wall_mat:
                row += 1
                data = [
                    space.id or "",
                    f"{space.name} / {room_type_name or 'N/A'}",
                    "",  # Surface Material ID
                    wall_mat,
                    "",  # Manufacturer
                    "",  # Absorption Coefficient (500 Hz)
                    "",  # Absorption Coefficient (1000 Hz)
                    "",  # Absorption Coefficient (2000 Hz)
                    space.wall_area or 0,
                    "Wall",
                    "Materials Database",
                    ""
                ]
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)

            # Add floor material if present
            if floor_mat:
                row += 1
                data = [
                    space.id or "",
                    f"{space.name} / {room_type_name or 'N/A'}",
                    "",  # Surface Material ID
                    floor_mat,
                    "",  # Manufacturer
                    "",  # Absorption Coefficient (500 Hz)
                    "",  # Absorption Coefficient (1000 Hz)
                    "",  # Absorption Coefficient (2000 Hz)
                    space.floor_area or 0,
                    "Floor",
                    "Materials Database",
                    ""
                ]
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)
        
        self.auto_size_columns(ws)
    
    def create_leed_background_noise_sheet(self, wb, project, session):
        """Create LEED Background Noise sheet"""
        ws = wb.create_sheet("LEED - Background Noise")
        
        # Headers matching LEED template
        headers = [
            "Room ID", "Room Name", "Type", "Sound Rating Method (NC/RC)",
            "Background Noise Level (dBA)",
            "Source of Noise Data (e.g. Spec Section, Acoustic Report)", "Notes"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Get spaces data with receiver results
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        for space in spaces:
            row += 1
            
            # Get latest receiver result if available
            latest_rec = space.get_latest_receiver_result() if hasattr(space, 'get_latest_receiver_result') else None
            nc_rating = getattr(latest_rec, 'nc_rating', None)
            dba_level = getattr(latest_rec, 'total_dba', None)
            
            rating_method = "NC" if nc_rating else ""
            
            # Get room type name from the room_type key
            room_type_name = ""
            if space.room_type and space.room_type in ROOM_TYPE_DEFAULTS:
                room_type_name = ROOM_TYPE_DEFAULTS[space.room_type]['name']
            
            data = [
                space.id or "",
                space.name or "",
                room_type_name or "",
                rating_method,
                dba_level or "",
                "HVAC Noise Calculation" if dba_level else "",
                f"NC-{int(nc_rating)}" if nc_rating else ""
            ]
            
            for col, value in enumerate(data, 1):
                cell = ws.cell(row=row, column=col, value=value)
                if col == 5 and isinstance(value, (int, float)):
                    cell.number_format = '0.0'
        
        self.auto_size_columns(ws)
    
    def create_leed_sound_transmission_sheet(self, wb, project, session):
        """Create LEED Sound Transmission sheet with partition data"""
        ws = wb.create_sheet("LEED - Sound Transmission")
        
        # Headers matching LEED template (updated for partition isolation)
        headers = [
            "Room ID", "Assembly ID", "Assembly Description", "Assembly Location",
            "Space Type", "Adjacent Space Type", "Min Required STC", 
            "STC Rating", "Sound Transmission Compliance", "Notes"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Get spaces with their partitions
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        for space in spaces:
            # Get partitions for this space
            partitions = session.query(SpacePartition).filter(
                SpacePartition.space_id == space.id
            ).all()
            
            if partitions:
                # Add a row for each partition
                for partition in partitions:
                    row += 1
                    
                    # Get assembly details from partition type
                    assembly_id = ""
                    assembly_desc = ""
                    source_doc = ""
                    
                    if partition.partition_type:
                        assembly_id = partition.partition_type.assembly_id or ""
                        assembly_desc = partition.partition_type.description or ""
                        source_doc = partition.partition_type.source_document or ""
                    
                    # Determine compliance
                    stc_rating = partition.effective_stc_rating
                    min_stc = partition.minimum_stc_required
                    
                    if stc_rating is not None and min_stc is not None:
                        compliance = "Yes" if stc_rating >= min_stc else "No"
                    else:
                        compliance = "N/A"
                    
                    data = [
                        space.room_id or space.id or "",
                        assembly_id,
                        assembly_desc,
                        partition.assembly_location or "",
                        space.space_type or "",
                        partition.adjacent_space_type or "",
                        min_stc or "",
                        stc_rating or "",
                        compliance,
                        partition.notes or ""
                    ]
                    
                    for col, value in enumerate(data, 1):
                        cell = ws.cell(row=row, column=col, value=value)
                        
                        # Color compliance column
                        if col == 9:  # Compliance column
                            if value == "Yes":
                                cell.fill = PatternFill(start_color="C8E6C9", end_color="C8E6C9", fill_type="solid")
                            elif value == "No":
                                cell.fill = PatternFill(start_color="FFCDD2", end_color="FFCDD2", fill_type="solid")
            else:
                # Space has no partitions - add a placeholder row
                row += 1
                
                # Get room type name from the room_type key
                room_type_name = space.space_type or ""
                if not room_type_name and space.room_type and space.room_type in ROOM_TYPE_DEFAULTS:
                    room_type_name = ROOM_TYPE_DEFAULTS[space.room_type]['name']
                
                data = [
                    space.room_id or space.id or "",
                    "",  # Assembly ID
                    "",  # Assembly Description
                    "",  # Assembly Location
                    room_type_name,
                    "",  # Adjacent Space Type
                    "",  # Min Required STC
                    "",  # STC Rating
                    "",  # Compliance
                    "No partitions assigned"
                ]
                
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)
        
        self.auto_size_columns(ws)
    
    def create_leed_wall_ceiling_floor_data_sheet(self, wb, project, session):
        """Create LEED Wall Ceiling Floor Data sheet"""
        ws = wb.create_sheet("LEED - Wall Ceiling Floor Data")
        
        # Headers matching LEED template
        headers = [
            "Assembly Location (Wall, Floor, Ceiling)", "Assembly ID / Description",
            "STC Rating", "Source of Assembly Data (e.g. A6.1 Wall Types)", "Notes"
        ]
        
        row = 1
        for col, header in enumerate(headers, 1):
            ws.cell(row=row, column=col, value=header)
            self.apply_header_style(ws, f'{get_column_letter(col)}{row}')
        
        # Get unique materials from all spaces
        spaces = session.query(Space).filter(Space.project_id == project.id).all()
        
        # Collect unique materials by location
        materials_by_location = {
            'Wall': set(),
            'Ceiling': set(),
            'Floor': set()
        }
        
        for space in spaces:
            # Use new materials system with fallback to legacy
            for wall_mat in space.get_all_wall_materials():
                materials_by_location['Wall'].add(wall_mat)
            for ceiling_mat in space.get_all_ceiling_materials():
                materials_by_location['Ceiling'].add(ceiling_mat)
            for floor_mat in space.get_all_floor_materials():
                materials_by_location['Floor'].add(floor_mat)
        
        # Add rows for each unique material
        for location in ['Wall', 'Ceiling', 'Floor']:
            for material in sorted(materials_by_location[location]):
                row += 1
                data = [
                    location,
                    material,
                    "",  # STC Rating (would need to be looked up from materials DB)
                    "Materials Database",
                    ""
                ]
                
                for col, value in enumerate(data, 1):
                    ws.cell(row=row, column=col, value=value)
        
        self.auto_size_columns(ws)
    
    def get_export_summary(self, project_id: int) -> Dict[str, Any]:
        """
        Get summary of what would be exported
        
        Args:
            project_id: Project ID
            
        Returns:
            Dictionary with export summary
        """
        try:
            session = get_session()
            project = session.query(Project).filter(Project.id == project_id).first()
            
            if not project:
                session.close()
                return {"error": "Project not found"}
            
            spaces = session.query(Space).filter(Space.project_id == project.id).all()
            hvac_paths = session.query(HVACPath).filter(HVACPath.project_id == project.id).all()
            hvac_components = session.query(HVACComponent).filter(HVACComponent.project_id == project.id).all()
            
            summary = {
                "project_name": project.name,
                "total_spaces": len(spaces),
                "spaces_with_rt60": len([s for s in spaces if s.calculated_rt60]),
                "total_hvac_paths": len(hvac_paths),
                "paths_with_noise": len([p for p in hvac_paths if p.calculated_noise]),
                "total_components": len(hvac_components),
                "sheets_to_export": [
                    "Project Summary",
                    "Spaces Analysis" if spaces else None,
                    "HVAC Paths" if hvac_paths else None,
                    "HVAC Components" if hvac_components else None,
                    "NC Analysis" if hvac_paths else None,
                    "LEED - Reverberation Time",
                    "LEED - Absorptive Materials",
                    "LEED - Background Noise",
                    "LEED - Sound Transmission",
                    "LEED - Wall Ceiling Floor Data"
                ]
            }
            
            # Filter out None sheets
            summary["sheets_to_export"] = [s for s in summary["sheets_to_export"] if s]
            
            session.close()
            return summary
            
        except Exception as e:
            return {"error": str(e)}

# Export the availability flag for compatibility
EXCEL_EXPORT_AVAILABLE = EXCEL_AVAILABLE