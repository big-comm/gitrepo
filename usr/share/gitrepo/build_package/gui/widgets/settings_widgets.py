"""Visible settings pages for Build Package navigation."""

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gitrepo.build_package.core.config import DEFAULT_ORGANIZATION, DESTINATION_NAMES, VALID_ORGANIZATIONS
from gitrepo.build_package.core.destination import token_usage
from gitrepo.build_package.core.token_store import TokenStore
from gitrepo.common.translation import _
from gi.repository import Adw, Gio, GLib, Gtk

from gitrepo.common.help_popover import help_button
from gitrepo.common.page_layout import page_body
from gitrepo.common.page_hero import BuildPackagePageHero as PageHero


class TokenSettingsWidget(Gtk.Box):
    """Explain and manage GitHub tokens without exposing their values."""

    def __init__(self, parent_window, show_hero: bool = True):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.parent_window = parent_window
        self._show_hero = show_hero
        self._token_rows = []
        self._create_ui()
        self._refresh_token_rows()

    def _create_ui(self):
        if self._show_hero:
            self.append(
                PageHero(
                    "build-package-repository",
                    _("Connect GitHub securely"),
                    _(
                        "Local Git commands do not need a token. A token is used only when this app asks GitHub to run package workflows or manage remote automation."
                    ),
                )
            )

        clamp, content = page_body(spacing=18)
        self.append(clamp)

        self.tokens_group = Adw.PreferencesGroup()
        self.tokens_group.set_title(_("Tokens saved on this computer"))
        self.tokens_group.set_description(
            _("Values are protected by the system keyring and are never displayed by this app.")
        )
        content.append(self.tokens_group)
        content.append(self._create_token_form())

    def _token_help(self):
        """Explain the token once, on demand, instead of as three rows."""
        return help_button(
            _("About GitHub access tokens"),
            _(
                "The token identifies your account so the app can start GitHub workflows that Git alone "
                "cannot. It authorizes one organization or user, and saving it does not verify its "
                "permissions. Package workflows need: repo, workflow, write:packages, delete:packages, "
                "read:org."
            ),
        )

    def _create_token_link_row(self):
        link_row = Adw.ActionRow()
        link_row.set_title(_("Create a classic access token on GitHub"))
        link_row.set_subtitle("github.com/settings/tokens → Generate new token (classic)")
        link_row.set_activatable(True)
        link_row.add_prefix(Gtk.Image.new_from_icon_name("web-browser-symbolic"))
        link_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        link_row.connect(
            "activated", lambda _row: Gio.AppInfo.launch_default_for_uri("https://github.com/settings/tokens", None)
        )
        return link_row

    def _create_token_form(self):
        add_group = Adw.PreferencesGroup()
        add_group.set_title(_("Save or replace an access token"))
        add_group.set_header_suffix(self._token_help())
        add_group.add(self._create_token_link_row())
        add_group.set_description(
            _(
                "Each token is saved for the organization where packages are built. GitRepo uses the one "
                "that matches the destination chosen on the Packages page."
            )
        )

        # A list, not free text: a token saved under any other name (a username,
        # say) is never read, and the build fails with an unexplained 403.
        self.token_org_row = Adw.ComboRow()
        self.token_org_row.set_title(_("Organization where packages are built"))
        self.token_org_row.set_subtitle_lines(0)
        names = Gtk.StringList()
        for organization in VALID_ORGANIZATIONS:
            names.append(DESTINATION_NAMES.get(organization, organization))
        self.token_org_row.set_model(names)
        current = getattr(getattr(self.parent_window, "build_package", None), "organization", DEFAULT_ORGANIZATION)
        if current in VALID_ORGANIZATIONS:
            self.token_org_row.set_selected(VALID_ORGANIZATIONS.index(current))
        self.token_org_row.connect("notify::selected", lambda *_args: self._describe_token_org())
        self._describe_token_org()
        add_group.add(self.token_org_row)

        self.token_value_entry = Adw.PasswordEntryRow()
        self.token_value_entry.set_title(_("Personal access token"))
        self.token_value_entry.connect("entry-activated", self._on_save_token)
        add_group.add(self.token_value_entry)

        save_row = Adw.ActionRow()
        save_row.set_title(_("Store in the system keyring"))
        save_row.set_subtitle(_("The token value will be cleared from this form after it is stored."))
        self.save_token_button = Gtk.Button(label=_("Save access token"))
        self.save_token_button.set_valign(Gtk.Align.CENTER)
        self.save_token_button.add_css_class("suggested-action")
        self.save_token_button.connect("clicked", self._on_save_token)
        save_row.add_suffix(self.save_token_button)
        add_group.add(save_row)
        return add_group

    def _selected_token_org(self) -> str:
        selected = self.token_org_row.get_selected()
        return VALID_ORGANIZATIONS[selected] if selected < len(VALID_ORGANIZATIONS) else DEFAULT_ORGANIZATION

    def _describe_token_org(self):
        self.token_org_row.set_subtitle(_("Saved as {0}").format(f"github.com/{self._selected_token_org()}"))

    def _refresh_token_rows(self):
        self._replace_token_rows([], _("Checking the system keyring…"))

        def worker():
            entries = TokenStore.read_all()
            GLib.idle_add(self._replace_token_rows, entries, None)

        threading.Thread(target=worker, daemon=True).start()

    def _replace_token_rows(self, entries, empty_title):
        for row in self._token_rows:
            self.tokens_group.remove(row)
        self._token_rows = []

        if not entries:
            row = Adw.ActionRow()
            row.set_title(empty_title or _("No access tokens saved"))
            row.set_subtitle("" if empty_title else _("Use the form below when you want to run a GitHub workflow."))
            self.tokens_group.add(row)
            self._token_rows.append(row)
            return False

        for organization, _token in entries:
            row = Adw.ActionRow()
            row.set_title(GLib.markup_escape_text(organization))
            used, usage = token_usage(organization)
            row.set_subtitle(GLib.markup_escape_text(usage))
            row.set_subtitle_lines(0)
            if not used:
                warning = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
                warning.add_css_class("status-warning")
                warning.set_tooltip_text(usage)
                row.add_prefix(warning)
            delete_button = Gtk.Button(icon_name="edit-delete-symbolic")
            delete_button.set_valign(Gtk.Align.CENTER)
            delete_button.add_css_class("destructive-action")
            delete_button.add_css_class("flat")
            delete_button.update_property(
                [Gtk.AccessibleProperty.LABEL], [_("Delete access token for {0}").format(organization)]
            )
            delete_button.connect("clicked", self._on_delete_token, organization)
            row.add_suffix(delete_button)
            self.tokens_group.add(row)
            self._token_rows.append(row)
        return False

    def _on_save_token(self, _widget):
        organization = self._selected_token_org()
        token = self.token_value_entry.get_text().strip()
        if not token:
            self.parent_window.show_error_toast(_("Paste the access token first."))
            return

        self.save_token_button.set_sensitive(False)

        def worker():
            saved = TokenStore.upsert(organization, token) and TokenStore.get_token(organization) == token
            GLib.idle_add(self._finish_token_save, organization, token, saved)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_token_save(self, organization, token, saved):
        self.save_token_button.set_sensitive(True)
        if not saved:
            self.parent_window.show_error_dialog(
                _("The token could not be saved. Unlock the system keyring and try again.")
            )
            return False

        api = getattr(getattr(self.parent_window, "build_package", None), "github_api", None)
        if api and api.organization.lower() == organization.lower():
            api.token = token
            api.headers = {
                "Accept": "application/vnd.github.v3+json",
                "Authorization": f"token {token}",
            }
        self.token_value_entry.set_text("")
        self.parent_window.show_toast(_("Access token saved in the system keyring"))
        self._refresh_token_rows()
        return False

    def _on_delete_token(self, _button, organization):
        def worker():
            GLib.idle_add(self._finish_token_delete, TokenStore.delete(organization))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_token_delete(self, deleted):
        if deleted:
            self.parent_window.show_toast(_("Access token removed"))
            self._refresh_token_rows()
        else:
            self.parent_window.show_error_dialog(
                _("The token could not be removed. Unlock the system keyring and try again.")
            )
        return False


class BehaviorSettingsWidget(Gtk.Box):
    """Directly accessible local Git behavior settings."""

    STRATEGIES = ("interactive", "auto-ours", "auto-theirs", "manual")

    def __init__(self, parent_window, settings, show_hero: bool = True):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.parent_window = parent_window
        self.settings = settings
        self._show_hero = show_hero
        self._is_syncing = False
        self._create_ui()
        self.sync_from_settings()

    def _create_ui(self):
        if self._show_hero:
            self.append(
                PageHero(
                    "build-package-advanced",
                    _("Choose how local Git operations behave"),
                    _(
                        "These settings affect work in the current repository. They do not connect to GitHub and do not require an access token."
                    ),
                )
            )

        clamp, content = page_body(spacing=18)
        self.append(clamp)
        content.append(self._create_conflict_group())
        content.append(self._create_version_group())

    def _create_conflict_group(self):
        conflict_group = Adw.PreferencesGroup()
        conflict_group.set_title(_("When downloaded and local changes conflict"))
        conflict_group.set_header_suffix(
            help_button(
                _("Protection against data loss"),
                _(
                    "Safety confirmations are part of the app and cannot be disabled: it always asks "
                    "before a force push, a hard reset, branch cleanup, tag deletion, or workflow deletion."
                ),
            )
        )
        conflict_group.set_description(
            _("Choose whether the app asks you what to keep or stops so you can resolve the conflict manually.")
        )
        self.strategy_row = Adw.ComboRow()
        self.strategy_row.set_title(_("Conflict resolution method"))
        strategies = Gtk.StringList()
        strategies.append(_("Ask each time"))
        strategies.append(_("Keep local changes"))
        strategies.append(_("Keep downloaded changes"))
        strategies.append(_("Resolve manually"))
        self.strategy_row.set_model(strategies)
        self.strategy_row.connect("notify::selected", self._on_strategy_changed)
        conflict_group.add(self.strategy_row)
        return conflict_group

    def _create_version_group(self):
        version_group = Adw.PreferencesGroup()
        version_group.set_title(_("Package version and defaults"))
        self.auto_version_row = Adw.SwitchRow()
        self.auto_version_row.set_title(_("Update the package version automatically"))
        self.auto_version_row.set_subtitle(
            _(
                "When a stable or extra package is published, raise the version from the commits since the last "
                "one and list it in the AppStream metainfo."
            )
        )
        self.auto_version_row.connect("notify::active", self._on_auto_version_changed)
        version_group.add(self.auto_version_row)

        reset_row = Adw.ActionRow()
        reset_row.set_title(_("Reset all Build Package settings"))
        reset_row.set_subtitle(_("Disable optional GitHub workflows and restore the recommended local Git behavior."))
        reset_button = Gtk.Button(label=_("Reset settings"))
        reset_button.set_valign(Gtk.Align.CENTER)
        reset_button.add_css_class("destructive-action")
        reset_button.connect("clicked", self._on_reset_clicked)
        reset_row.add_suffix(reset_button)
        version_group.add(reset_row)
        return version_group

    def sync_from_settings(self):
        self._is_syncing = True
        strategy = self.settings.get("conflict_strategy", "interactive")
        self.strategy_row.set_selected(self.STRATEGIES.index(strategy) if strategy in self.STRATEGIES else 0)
        self.auto_version_row.set_active(self.settings.get("auto_version_bump", True))
        self._is_syncing = False

    def _on_strategy_changed(self, combo, _pspec):
        if self._is_syncing:
            return
        selected = combo.get_selected()
        if selected >= len(self.STRATEGIES):
            return
        if not self.settings.set("conflict_strategy", self.STRATEGIES[selected]):
            self.sync_from_settings()
            self.parent_window.show_error_toast(_("The conflict setting could not be saved."))
            return
        resolver = getattr(getattr(self.parent_window, "build_package", None), "conflict_resolver", None)
        if resolver:
            resolver.strategy = self.STRATEGIES[selected]

    def _on_auto_version_changed(self, switch, _pspec):
        if self._is_syncing:
            return
        if not self.settings.set("auto_version_bump", switch.get_active()):
            self.sync_from_settings()
            self.parent_window.show_error_toast(_("The version setting could not be saved."))

    def _on_reset_clicked(self, _button):
        dialog = Adw.AlertDialog.new(
            _("Reset all settings?"),
            _("Optional GitHub workflows will be disabled and local Git behavior will return to its defaults."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("reset", _("Reset settings"))
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_reset_response)
        dialog.present(self.get_root())

    def _on_reset_response(self, dialog, response):
        if response == "reset":
            if self.settings.reset():
                self.sync_from_settings()
                self.parent_window.refresh_features()
                self.parent_window.show_toast(_("Settings restored"))
            else:
                self.parent_window.show_error_dialog(_("Settings could not be restored. Try again."))
