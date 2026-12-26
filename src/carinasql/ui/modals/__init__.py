# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Modal dialogs package re-exporting all public CarinaSQL dialog classes."""

from __future__ import annotations

from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import (
    AboutModal,
    ActionOption,
    ConfirmSqlModal,
    DatabasePickerModal,
    FilePathModal,
    ObjectActionsModal,
    QueryHistoryModal,
    QuickJumpModal,
    SqlNameModal,
    TransactionPromptModal,
)
from carinasql.ui.modals.connection import ConnectionModal, PasswordPromptModal
from carinasql.ui.modals.data import (
    CellDetailModal,
    EditCellModal,
    InsertRowModal,
    ObjectDdlModal,
)
from carinasql.ui.modals.io import (
    CsvImportModal,
    ExportConfig,
    ExportModal,
    RunScriptConfig,
    RunScriptModal,
)
from carinasql.ui.modals.sessions import SessionsModal
from carinasql.ui.modals.table_designer import (
    TableDesignerModal,
    TableDesignResult,
    TableDesignState,
)

__all__ = [
    "AboutModal",
    "ActionOption",
    "BaseModal",
    "CellDetailModal",
    "ConfirmSqlModal",
    "ConnectionModal",
    "CsvImportModal",
    "DatabasePickerModal",
    "EditCellModal",
    "ExportConfig",
    "ExportModal",
    "FilePathModal",
    "InsertRowModal",
    "ObjectActionsModal",
    "ObjectDdlModal",
    "PasswordPromptModal",
    "QueryHistoryModal",
    "QuickJumpModal",
    "RunScriptConfig",
    "RunScriptModal",
    "SessionsModal",
    "SqlNameModal",
    "TableDesignResult",
    "TableDesignState",
    "TableDesignerModal",
    "TransactionPromptModal",
]
