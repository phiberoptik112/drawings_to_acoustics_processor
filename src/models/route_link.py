"""A duct riser: the link between a point on one drawing page and a point on another."""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String

from .database import Base


class RouteLink(Base):
    """Joins two pages so one duct route can run across them.

    Each end is drawn as a 'riser' component on its page carrying this row's id
    (``route_link_id``), so the markers can be moved or deleted like any other
    component. This row holds what the two ends share: which pages they are on
    and the length of duct between them, which no plan page shows.
    """
    __tablename__ = 'route_links'

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    name = Column(String(50), nullable=False)  # "R1"

    from_drawing_id = Column(Integer, ForeignKey('drawings.id'), nullable=False)
    from_page = Column(Integer, nullable=False)
    to_drawing_id = Column(Integer, ForeignKey('drawings.id'), nullable=False)
    to_page = Column(Integer, nullable=False)

    length_ft = Column(Float, nullable=False)
    # True while length_ft is the difference between the two floor elevations;
    # False once a length has been typed in, which elevations then leave alone
    length_from_floors = Column(Boolean, default=False)

    created_date = Column(DateTime, default=datetime.utcnow)

    @property
    def ends(self):
        return ((self.from_drawing_id, self.from_page), (self.to_drawing_id, self.to_page))

    def other_end(self, drawing_id, page_number):
        """(drawing_id, page_number) of the end that is not on the given page."""
        start, end = self.ends
        return end if (drawing_id, page_number) == start else start

    def __repr__(self):
        return f"<RouteLink(id={self.id}, name='{self.name}', {self.ends}, {self.length_ft} ft)>"
