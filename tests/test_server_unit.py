import ast
import asyncio
import base64
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from mcp_google_sheets import server


class FakeRequest:
    def __init__(self, result):
        self.result = result

    def execute(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class RecordingValuesResource:
    def __init__(self):
        self.calls = []
        self.get_results = {}
        self.update_result = {"updatedCells": 4}
        self.batch_update_result = {"totalUpdatedCells": 4}

    def get(self, **kwargs):
        self.calls.append(("values.get", kwargs))
        result = self.get_results.get(kwargs.get("range"), {"values": []})
        return FakeRequest(result)

    def update(self, **kwargs):
        self.calls.append(("values.update", kwargs))
        return FakeRequest(self.update_result)

    def batchUpdate(self, **kwargs):
        self.calls.append(("values.batchUpdate", kwargs))
        return FakeRequest(self.batch_update_result)


class RecordingSheetsSubresource:
    def __init__(self):
        self.calls = []
        self.copy_result = {"sheetId": 99, "title": "Copy of Sheet1"}

    def copyTo(self, **kwargs):
        self.calls.append(("sheets.copyTo", kwargs))
        return FakeRequest(self.copy_result)


class RecordingSpreadsheetsResource:
    def __init__(self):
        self.calls = []
        self.values_resource = RecordingValuesResource()
        self.sheets_resource = RecordingSheetsSubresource()
        self.metadata = {
            "properties": {"title": "Book"},
            "sheets": [
                {"properties": {"title": "Sheet1", "sheetId": 123}},
                {"properties": {"title": "Data", "sheetId": 456}},
            ],
        }
        self.batch_update_result = {"replies": [{"addChart": {"chart": {"chartId": 7}}}]}

    def get(self, **kwargs):
        self.calls.append(("spreadsheets.get", kwargs))
        return FakeRequest(self.metadata)

    def values(self):
        return self.values_resource

    def sheets(self):
        return self.sheets_resource

    def batchUpdate(self, **kwargs):
        self.calls.append(("spreadsheets.batchUpdate", kwargs))
        return FakeRequest(self.batch_update_result)


class RecordingSheetsService:
    def __init__(self):
        self.spreadsheets_resource = RecordingSpreadsheetsResource()

    def spreadsheets(self):
        return self.spreadsheets_resource


class RecordingFilesResource:
    def __init__(self):
        self.calls = []
        self.create_result = {
            "id": "spreadsheet-id",
            "name": "Created Sheet",
            "parents": ["folder-id"],
        }
        self.list_result = {
            "files": [
                {
                    "id": "one",
                    "name": "Budget 2026",
                    "createdTime": "2026-01-01T00:00:00Z",
                    "modifiedTime": "2026-01-02T00:00:00Z",
                    "owners": [{"emailAddress": "owner@example.com"}],
                    "webViewLink": "https://example.test/sheet",
                    "parents": ["folder-id"],
                }
            ]
        }

    def create(self, **kwargs):
        self.calls.append(("files.create", kwargs))
        return FakeRequest(self.create_result)

    def list(self, **kwargs):
        self.calls.append(("files.list", kwargs))
        return FakeRequest(self.list_result)


class RecordingDriveService:
    def __init__(self):
        self.files_resource = RecordingFilesResource()

    def files(self):
        return self.files_resource


def fake_ctx(sheets_service=None, drive_service=None, folder_id=None):
    lifespan_context = SimpleNamespace(
        sheets_service=sheets_service,
        drive_service=drive_service,
        folder_id=folder_id,
    )
    request_context = SimpleNamespace(lifespan_context=lifespan_context)
    return SimpleNamespace(request_context=request_context)


class ParseEnabledToolsTests(unittest.TestCase):
    def test_cli_include_tools_takes_precedence_over_environment(self):
        with patch.object(sys, "argv", ["mcp-google-sheets", "--include-tools", "a, b"]):
            with patch.dict(os.environ, {"ENABLED_TOOLS": "c"}, clear=False):
                self.assertEqual(server._parse_enabled_tools(), {"a", "b"})

    def test_empty_configuration_enables_all_tools(self):
        with patch.object(sys, "argv", ["mcp-google-sheets"]):
            with patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(server._parse_enabled_tools())


class StdioSafetyTests(unittest.TestCase):
    def test_server_module_does_not_call_print(self):
        source_path = os.path.abspath(server.__file__)
        with open(source_path, "r", encoding="utf-8") as source_file:
            tree = ast.parse(source_file.read(), filename=source_path)

        print_calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ]

        self.assertEqual(print_calls, [])

    def test_main_writes_no_diagnostics_to_stdout(self):
        with patch.object(server.mcp, "run") as run:
            with patch.object(server, "_configure_logging"):
                with patch.object(server.logger, "info"):
                    with patch.object(sys, "argv", ["mcp-google-sheets"]):
                        with redirect_stdout(StringIO()) as stdout:
                            server.main()

        self.assertEqual(stdout.getvalue(), "")
        run.assert_called_once_with(transport="stdio")

    def test_main_configures_logging(self):
        with patch.object(server.mcp, "run") as run:
            with patch.object(server, "_configure_logging") as configure_logging:
                with patch.object(server.logger, "info"):
                    with patch.object(sys, "argv", ["mcp-google-sheets"]):
                        server.main()

        configure_logging.assert_called_once_with()
        run.assert_called_once_with(transport="stdio")


class A1HelperTests(unittest.TestCase):
    def test_column_index_to_letter(self):
        self.assertEqual(server._column_index_to_letter(0), "A")
        self.assertEqual(server._column_index_to_letter(25), "Z")
        self.assertEqual(server._column_index_to_letter(26), "AA")
        self.assertEqual(server._column_index_to_letter(701), "ZZ")

    def test_parse_a1_range(self):
        self.assertEqual(
            server._parse_a1_notation("B2:D5"),
            {
                "startColumnIndex": 1,
                "startRowIndex": 1,
                "endColumnIndex": 4,
                "endRowIndex": 5,
            },
        )

    def test_parse_column_range(self):
        self.assertEqual(
            server._parse_a1_notation("A:C"),
            {"startColumnIndex": 0, "endColumnIndex": 3},
        )

    def test_parse_invalid_a1_range_raises(self):
        with self.assertRaises(ValueError):
            server._parse_a1_notation("not a range")

    def test_split_chart_source_ranges_splits_multi_column_table(self):
        source_range = {
            "sheetId": 123,
            "startRowIndex": 0,
            "endRowIndex": 3,
            "startColumnIndex": 0,
            "endColumnIndex": 3,
        }

        domain_range, series_ranges = server._split_chart_source_ranges(source_range)

        self.assertEqual(
            domain_range,
            {
                "sheetId": 123,
                "startRowIndex": 0,
                "endRowIndex": 3,
                "startColumnIndex": 0,
                "endColumnIndex": 1,
            },
        )
        self.assertEqual(
            series_ranges,
            [
                {
                    "sheetId": 123,
                    "startRowIndex": 0,
                    "endRowIndex": 3,
                    "startColumnIndex": 1,
                    "endColumnIndex": 2,
                },
                {
                    "sheetId": 123,
                    "startRowIndex": 0,
                    "endRowIndex": 3,
                    "startColumnIndex": 2,
                    "endColumnIndex": 3,
                },
            ],
        )


class ToolRequestConstructionTests(unittest.TestCase):
    def test_get_sheet_data_uses_values_api_by_default(self):
        sheets_service = RecordingSheetsService()
        values_resource = sheets_service.spreadsheets_resource.values_resource
        values_resource.get_results["Sheet1!A1:B2"] = {"values": [["a", "b"]]}

        result = server.get_sheet_data(
            "spreadsheet-id",
            "Sheet1",
            "A1:B2",
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(
            result,
            {
                "spreadsheetId": "spreadsheet-id",
                "valueRanges": [{"range": "Sheet1!A1:B2", "values": [["a", "b"]]}],
            },
        )
        self.assertEqual(
            values_resource.calls[-1],
            (
                "values.get",
                {"spreadsheetId": "spreadsheet-id", "range": "Sheet1!A1:B2"},
            ),
        )

    def test_update_cells_uses_user_entered_values(self):
        sheets_service = RecordingSheetsService()

        result = server.update_cells(
            "spreadsheet-id",
            "Sheet1",
            "A1:B2",
            [[1, 2], [3, 4]],
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(result, {"updatedCells": 4})
        self.assertEqual(
            sheets_service.spreadsheets_resource.values_resource.calls[-1],
            (
                "values.update",
                {
                    "spreadsheetId": "spreadsheet-id",
                    "range": "Sheet1!A1:B2",
                    "valueInputOption": "USER_ENTERED",
                    "body": {"values": [[1, 2], [3, 4]]},
                },
            ),
        )

    def test_batch_update_rejects_empty_requests_before_api_call(self):
        sheets_service = RecordingSheetsService()

        result = server.batch_update(
            "spreadsheet-id",
            [],
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(result, {"error": "requests list cannot be empty"})
        self.assertEqual(sheets_service.spreadsheets_resource.calls, [])

    def test_batch_update_sends_raw_requests(self):
        sheets_service = RecordingSheetsService()
        requests = [{"updateSheetProperties": {"fields": "title"}}]

        result = server.batch_update(
            "spreadsheet-id",
            requests,
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(result, {"replies": [{"addChart": {"chart": {"chartId": 7}}}]})
        self.assertEqual(
            sheets_service.spreadsheets_resource.calls[-1],
            (
                "spreadsheets.batchUpdate",
                {"spreadsheetId": "spreadsheet-id", "body": {"requests": requests}},
            ),
        )

    def test_add_rows_builds_insert_dimension_request(self):
        sheets_service = RecordingSheetsService()

        server.add_rows(
            "spreadsheet-id",
            "Sheet1",
            3,
            start_row=2,
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        _, call = sheets_service.spreadsheets_resource.calls[-1]
        self.assertEqual(call["spreadsheetId"], "spreadsheet-id")
        self.assertEqual(
            call["body"]["requests"][0]["insertDimension"],
            {
                "range": {
                    "sheetId": 123,
                    "dimension": "ROWS",
                    "startIndex": 2,
                    "endIndex": 5,
                },
                "inheritFromBefore": True,
            },
        )

    def test_add_rows_returns_error_for_missing_sheet(self):
        sheets_service = RecordingSheetsService()

        result = server.add_rows(
            "spreadsheet-id",
            "Missing",
            1,
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(result, {"error": "Sheet 'Missing' not found"})

    def test_create_spreadsheet_targets_requested_folder(self):
        drive_service = RecordingDriveService()

        with patch.object(server.logger, "info"):
            result = server.create_spreadsheet(
                "Created Sheet",
                folder_id="folder-id",
                ctx=fake_ctx(drive_service=drive_service),
            )

        self.assertEqual(
            result,
            {
                "spreadsheetId": "spreadsheet-id",
                "title": "Created Sheet",
                "folder": "folder-id",
            },
        )
        self.assertEqual(
            drive_service.files_resource.calls[-1],
            (
                "files.create",
                {
                    "supportsAllDrives": True,
                    "body": {
                        "name": "Created Sheet",
                        "mimeType": "application/vnd.google-apps.spreadsheet",
                        "parents": ["folder-id"],
                    },
                    "fields": "id, name, parents",
                },
            ),
        )

    def test_search_spreadsheets_clamps_page_size_and_returns_metadata(self):
        drive_service = RecordingDriveService()

        result = server.search_spreadsheets(
            "budget",
            max_results=500,
            ctx=fake_ctx(drive_service=drive_service),
        )

        self.assertEqual(result[0]["id"], "one")
        self.assertEqual(result[0]["owners"], ["owner@example.com"])
        _, call = drive_service.files_resource.calls[-1]
        self.assertEqual(call["pageSize"], 100)
        self.assertIn("name contains 'budget'", call["q"])
        self.assertIn("fullText contains 'budget'", call["q"])

    def test_find_in_spreadsheet_searches_cells_case_insensitively(self):
        sheets_service = RecordingSheetsService()
        values_resource = sheets_service.spreadsheets_resource.values_resource
        values_resource.get_results["Sheet1"] = {
            "values": [["Name", "Role"], ["Ada Lovelace", "Engineer"]]
        }
        values_resource.get_results["Data"] = {"values": [["Other"]]}

        result = server.find_in_spreadsheet(
            "spreadsheet-id",
            "ada",
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertEqual(result, [{"sheet": "Sheet1", "cell": "A2", "value": "Ada Lovelace"}])

    def test_add_chart_rejects_invalid_chart_type_before_api_call(self):
        sheets_service = RecordingSheetsService()

        result = server.add_chart(
            "spreadsheet-id",
            "Sheet1",
            "BAD",
            "A1:B2",
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertIn("Invalid chart type", result["error"])
        self.assertEqual(sheets_service.spreadsheets_resource.calls, [])

    def test_add_chart_builds_batch_update_request(self):
        sheets_service = RecordingSheetsService()

        result = server.add_chart(
            "spreadsheet-id",
            "Sheet1",
            "line",
            "A1:B5",
            title="Trend",
            x_axis_label="Month",
            y_axis_label="Value",
            position_x=10,
            position_y=20,
            width=300,
            height=200,
            ctx=fake_ctx(sheets_service=sheets_service),
        )

        self.assertTrue(result["success"])
        _, call = sheets_service.spreadsheets_resource.calls[-1]
        add_chart = call["body"]["requests"][0]["addChart"]["chart"]
        self.assertEqual(call["spreadsheetId"], "spreadsheet-id")
        self.assertEqual(add_chart["spec"]["title"], "Trend")
        self.assertEqual(add_chart["spec"]["basicChart"]["chartType"], "LINE")
        self.assertEqual(
            add_chart["spec"]["basicChart"]["domains"][0]["domain"]["sourceRange"]["sources"],
            [
                {
                    "sheetId": 123,
                    "startColumnIndex": 0,
                    "startRowIndex": 0,
                    "endColumnIndex": 1,
                    "endRowIndex": 5,
                }
            ],
        )
        self.assertEqual(
            add_chart["spec"]["basicChart"]["series"][0]["series"]["sourceRange"]["sources"],
            [
                {
                    "sheetId": 123,
                    "startColumnIndex": 1,
                    "startRowIndex": 0,
                    "endColumnIndex": 2,
                    "endRowIndex": 5,
                }
            ],
        )
        self.assertEqual(
            add_chart["position"]["overlayPosition"],
            {
                "anchorCell": {"sheetId": 123, "rowIndex": 0, "columnIndex": 0},
                "offsetXPixels": 10,
                "offsetYPixels": 20,
                "widthPixels": 300,
                "heightPixels": 200,
            },
        )


class CredentialsFromConfigTests(unittest.TestCase):
    def test_valid_service_account_config_returns_credentials(self):
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
        except ImportError:
            self.skipTest("cryptography not available")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        info = {
            "type": "service_account",
            "project_id": "test-project",
            "private_key": pem,
            "client_email": "bot@test-project.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
        config = base64.b64encode(json.dumps(info).encode()).decode()
        with patch.object(server.logger, "info"):
            creds = server._credentials_from_config(config)
        self.assertIsNotNone(creds)
        self.assertEqual(
            creds.service_account_email,
            "bot@test-project.iam.gserviceaccount.com",
        )

    def test_garbage_base64_returns_none_instead_of_raising(self):
        with patch.object(server.logger, "error") as log_error:
            self.assertIsNone(server._credentials_from_config("!!!not-base64!!!"))
        log_error.assert_called_once()

    def test_oauth_client_secrets_returns_none_instead_of_raising(self):
        oauth = {"installed": {"client_id": "x", "client_secret": "y"}}
        config = base64.b64encode(json.dumps(oauth).encode()).decode()
        with patch.object(server.logger, "error") as log_error:
            self.assertIsNone(server._credentials_from_config(config))
        log_error.assert_called_once()

    def test_corrupt_private_key_returns_none_instead_of_raising(self):
        info = {
            "type": "service_account",
            "client_email": "bot@test-project.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
            "private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n",
        }
        config = base64.b64encode(json.dumps(info).encode()).decode()
        with patch.object(server.logger, "error") as log_error:
            self.assertIsNone(server._credentials_from_config(config))
        log_error.assert_called_once()


class DeferredAuthTests(unittest.TestCase):
    """Bad credentials must not kill the MCP transport (initialize).

    A client/gateway that cannot reconnect on its own stays usable:
    tool calls fail with a clear tool-level error and authentication is
    retried on the next call, so fixing the credential file heals the
    server without restart or reconnect.
    """

    def test_lifespan_yields_context_when_all_auth_methods_fail(self):
        async def enter_lifespan():
            async with server.spreadsheet_lifespan(server.mcp) as ctx:
                return ctx

        with patch.object(
            server,
            "_load_credentials",
            side_effect=Exception("All authentication methods failed. Please configure credentials."),
        ), patch.object(server.logger, "error") as log_error:
            ctx = asyncio.run(enter_lifespan())

        log_error.assert_called_once()
        self.assertIsNone(ctx.folder_id)
        with patch.object(
            server,
            "_load_credentials",
            side_effect=Exception("All authentication methods failed. Please configure credentials."),
        ):
            with self.assertRaises(RuntimeError) as cm:
                _ = ctx.sheets_service
        self.assertIn("service unavailable", str(cm.exception))
        self.assertIn("All authentication methods failed", str(cm.exception))

    def test_sheets_service_retries_after_failure_then_caches_success(self):
        ctx = server.SpreadsheetContext()
        with patch.object(
            server,
            "_load_credentials",
            side_effect=[Exception("no creds yet"), "creds"],
        ) as load, patch.object(
            server, "_build_services", return_value=("sheets-svc", "drive-svc")
        ) as build:
            with self.assertRaises(RuntimeError):
                _ = ctx.sheets_service
            self.assertEqual(ctx.sheets_service, "sheets-svc")
            # Cached after first success: no further auth/build attempts.
            self.assertEqual(ctx.sheets_service, "sheets-svc")
        self.assertEqual(load.call_count, 2)
        build.assert_called_once_with("creds")

    def test_prebuilt_services_are_returned_without_rebuilding(self):
        ctx = server.SpreadsheetContext(_sheets_service="sheets-svc", _drive_service="drive-svc")
        with patch.object(
            server, "_load_credentials", side_effect=AssertionError("must not be called")
        ):
            self.assertEqual(ctx.sheets_service, "sheets-svc")

    def test_drive_service_is_none_when_drive_scope_not_enabled(self):
        ctx = server.SpreadsheetContext()
        sheets_only = ["https://www.googleapis.com/auth/spreadsheets"]
        with patch.object(server, "SCOPES", sheets_only), patch.object(
            server, "_load_credentials", side_effect=AssertionError("must not be called")
        ):
            self.assertIsNone(ctx.drive_service)


class AvailableRoomsTests(unittest.TestCase):
    def test_is_cell_uncolored_variants(self):
        self.assertTrue(server._is_cell_uncolored(None))
        self.assertTrue(server._is_cell_uncolored({}))
        self.assertTrue(
            server._is_cell_uncolored(
                {"effectiveFormat": {"backgroundColorStyle": {"themeColor": "BACKGROUND"}}}
            )
        )
        self.assertTrue(
            server._is_cell_uncolored(
                {"effectiveFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}}}
            )
        )
        self.assertFalse(
            server._is_cell_uncolored(
                {"effectiveFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1}}}}
            )
        )
        self.assertFalse(
            server._is_cell_uncolored(
                {"effectiveFormat": {"backgroundColorStyle": {"rgbColor": {}}}}
            )
        )

    def test_get_available_rooms_splits_full_and_partial_availability(self):
        svc = RecordingSheetsService()
        res = svc.spreadsheets_resource
        # Row 2 header layout (e.g. STUDIO tab)
        res.values_resource.get_results["Sheet1!1:5"] = {
            "values": [
                [""],
                ["NGÀY", "THỨ", "OS506.01\nSTU", "BS1615.03\n7.5", "OS516.13\n10,0"],
                ["01/01/2027", "Thứ Sáu"],
            ]
        }
        res.values_resource.get_results["Sheet1!A:A"] = {
            "values": [
                [""],
                ["NGÀY"],
                ["01/01/2027"],
                ["02/01/2027"],
                ["03/01/2027"],
                ["04/01/2027"],
            ]
        }

        white = {"effectiveFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}}}
        yellow = {"effectiveFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1}}}}
        white_with_booking = {
            "formattedValue": "Kim Hương 900",
            "effectiveFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}},
        }
        grid_payload = {
            "sheets": [
                {
                    "data": [
                        {
                            "rowData": [
                                {"values": [yellow, white, white]},               # 02/01/2027
                                {"values": [yellow, white, white_with_booking]},  # 03/01/2027 (text -> booked)
                                {"values": [yellow, white, white]},               # 04/01/2027
                            ]
                        }
                    ]
                }
            ]
        }

        def custom_get(**kwargs):
            res.calls.append(("spreadsheets.get", kwargs))
            if kwargs.get("includeGridData"):
                return FakeRequest(grid_payload)
            return FakeRequest(res.metadata)

        res.get = custom_get

        result = server.check_room_availability(
            spreadsheet_id="book-1",
            sheet_gid="123",
            start_date="2/1/2027",
            end_date="4/1/2027",
            ctx=fake_ctx(sheets_service=svc),
        )

        self.assertEqual(result["sheet"], "Sheet1")
        self.assertEqual(result["date_range"], "02/01/2027 -> 04/01/2027")
        self.assertEqual(result["total_days"], 3)
        self.assertEqual(result["fully_available_count"], 1)
        self.assertEqual(result["fully_available_rooms"], "BS1615.03 7.5")
        self.assertEqual(result["partially_available_count"], 1)
        self.assertEqual(
            result["partially_available_rooms"],
            "OS516.13 10,0: 02/01/2027, 04/01/2027",
        )
        grid_calls = [kw for name, kw in res.calls if name == "spreadsheets.get" and kw.get("includeGridData")]
        self.assertEqual(len(grid_calls), 1)
        self.assertEqual(grid_calls[0]["ranges"], ["Sheet1!C4:E6"])
        self.assertIn("formattedValue", grid_calls[0]["fields"])
        self.assertIn("effectiveFormat", grid_calls[0]["fields"])

    def test_get_available_rooms_auto_detects_row1_header_and_room_filter(self):
        svc = RecordingSheetsService()
        res = svc.spreadsheets_resource
        # Row 1 header layout (e.g. "2 PHÒNG NGỦ" / "3 PHÒNG NGỦ" tabs)
        res.values_resource.get_results["Sheet1!1:5"] = {
            "values": [
                ["NGÀY", "THỨ", "OS506.01\nSTU", "BS1615.03\n7.5"],
                ["02/01/2027", "Thứ Bảy"],
            ]
        }
        res.values_resource.get_results["Sheet1!A:A"] = {
            "values": [["NGÀY"], ["02/01/2027"], ["03/01/2027"]]
        }
        grid_payload = {
            "sheets": [{"data": [{"rowData": [{"values": [{}]}, {"values": [{}]}]}]}]
        }

        def custom_get(**kwargs):
            res.calls.append(("spreadsheets.get", kwargs))
            return FakeRequest(grid_payload)

        res.get = custom_get

        result = server.check_room_availability(
            spreadsheet_id="book-1",
            sheet="Sheet1",
            start_date="02/01/2027",
            end_date="03/01/2027",
            room_code="BS1615",
            only_fully_available=True,
            ctx=fake_ctx(sheets_service=svc),
        )

        self.assertEqual(result["fully_available_count"], 1)
        self.assertEqual(result["fully_available_rooms"], "BS1615.03 7.5")
        self.assertNotIn("partially_available_rooms", result)
        grid_calls = [kw for name, kw in res.calls if name == "spreadsheets.get" and kw.get("includeGridData")]
        self.assertEqual(grid_calls[0]["ranges"], ["Sheet1!D2:D3"])


if __name__ == "__main__":
    unittest.main()
