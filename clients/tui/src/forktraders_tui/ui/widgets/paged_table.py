"""Paged DataTable widget that wraps across page boundaries on Up/Down/PageUp/PageDown."""

from __future__ import annotations

from collections.abc import Callable

from textual.message import Message
from textual.widgets import DataTable


class PagedDataTable(DataTable):
    """DataTable that posts `PageBoundary` when navigating past the first or last row."""

    class PageBoundary(Message):
        """Posted when the cursor steps past the top/bottom row or PageUp/PageDown is pressed."""

        def __init__(
            self,
            table: PagedDataTable,
            direction: int,
            *,
            jump: bool = False,
        ) -> None:
            super().__init__()
            self.table = table
            self.direction = direction
            self.jump = jump

        @property
        def control(self) -> PagedDataTable:
            return self.table

    def action_cursor_up(self) -> None:
        if self.row_count > 0 and self.cursor_row <= 0:
            self.post_message(self.PageBoundary(self, -1))
            return
        super().action_cursor_up()

    def action_cursor_down(self) -> None:
        if self.row_count > 0 and self.cursor_row >= self.row_count - 1:
            self.post_message(self.PageBoundary(self, 1))
            return
        super().action_cursor_down()

    def action_page_up(self) -> None:
        if self.row_count > 0:
            self.post_message(self.PageBoundary(self, -1, jump=True))

    def action_page_down(self) -> None:
        if self.row_count > 0:
            self.post_message(self.PageBoundary(self, 1, jump=True))


def apply_page_boundary(
    event: PagedDataTable.PageBoundary,
    total_pages: int,
    step_page: Callable[[int], None],
    on_row_moved: Callable[[int], None] | None = None,
) -> None:
    """Handle a `PageBoundary` event by stepping pages or wrapping within a single page."""
    table = event.table
    if total_pages > 1:
        step_page(event.direction)
        if table.row_count > 0:
            target_row = 0 if (event.direction > 0 or event.jump) else table.row_count - 1
            table.move_cursor(row=target_row)
            if on_row_moved is not None:
                on_row_moved(target_row)
    elif not event.jump and table.row_count > 1:
        target_row = table.row_count - 1 if event.direction < 0 else 0
        table.move_cursor(row=target_row)
        if on_row_moved is not None:
            on_row_moved(target_row)
