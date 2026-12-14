# skins

The skin gallery: skins and their images, search, browsing by category, a skin's own page and share link, your skins (edit, delete), upload and publish from the editor, votes, favorites, reports, and wearing a skin on bonk.io. It was the original do-everything app; RFC-0001 Phase 5 moved everything else out, and step 5.6b gave what's left the RFC's layout.

**Owns:** the `Skin` model and what changes it (votes, favorites, reports, images, imports), the gallery pages and the skin-card JSON endpoints. **Does not own:** signing in or the bonk.io session (`accounts`), players and profiles (`players`), leaderboards (`stats`), talking to bonk.io, the render service, Cloudflare or BonkBot (`integrations/`).

## Routes

Names are in the `skins` namespace (`app_name` in `skins/urls.py`): `{% url 'skins:<name>' %}`, `reverse("skins:<name>")`.

All in `skins/urls.py`; views in `skins/views/`, one module per area.

| Path | Name | View |
|---|---|---|
| `/search/` | `search_skins` | `views/search.py` (index-backed, time-limited: [search.md](../search.md)) |
| `/skins/detail/<id>`, `/skins/share/<id>/<uuid>/` | `skin_detail`, `share_skin` | `views/skin_detail.py`, `views/share.py` (old share links: a permanent redirect to the skin page) |
| `/new/`, `/categories/`, `/category/<slug>/` | `new_releases`, `category_index`, `category_detail` | `views/browse.py` (categories and their queries: `categories.py`) |
| `/my-profile/` (redirect to your profile's Skins tab), `/skin/<id>/edit/`, `/skin/<id>/delete/`, `/skins/bulk-delete/` (JSON, POST, owner only) | `my_profile`, `edit_skin`, `delete_skin`, `bulk_delete_skins` | `views/my_skins.py`; edit rules in `editing.py`; the owner tools on the profile's Skins tab are `partials/_skin_owner_dialogs.html`, `js/skin_owner.js`, `css/skin_owner.css` |
| `/upload/` | `upload_skin` | `views/upload.py` (BonkLeagues link → `skin_import.py`) |
| `/skins/<id>/rerender/` | `rerender_skin` | `views/rerender.py` (staff; the re-render itself is `rerender.py`) |
| `/moderation/`, `/moderation/skins/<id>/decide/` | `moderation`, `moderation_decide` | `views/moderation.py` (staff only, `core.auth_guards.staff_required`; the work is `moderation.py`) |
| `/api/` | `api_index` | `views/api_index.py` |
| `/api/skins/<id>/vote/`, `…/favorite/`, `…/report/` | `api_vote_skin`, `api_toggle_favorite`, `report_skin` | `views/votes.py`, `views/report.py` |
| `/api/skins/<id>/wear/`, `/api/skins/wear-code/`, `/api/bonk/login/` | `wear_skin`, `wear_skin_code`, `bonk_login_for_wear` | `views/wear.py` |
| `/api/publish-skin/`, `/api/bot/skins/` | `publish_skin`, `api_bot_submit_skin` | `views/publish.py` (the editor: a new skin, or with `update=<id>` an update over one of your own skins; optional `tags`), `views/bot_skins.py` (BonxBot) |
| `/api/drafts/`, `/api/drafts/<id>/`, `…/delete/`, `…/versions/`, `…/versions/<n>/` (GET, or POST a `label`), `/api/my-skins/` | `api_drafts`, `api_draft`, `api_draft_delete`, `api_draft_versions`, `api_draft_version`, `api_my_skins` | `views/drafts.py` (the skin editor's cloud drafts; rules in `drafts.py`); `views/my_skins.py` (your published skins, for the editor's Skins page) |
| `/api/editor-settings/` (GET, or POST `recent_colours`) | `api_editor_settings` | `views/editor_settings.py` (the skin editor's settings that follow your account; rules in `editor_settings.py`) |
| `/matchmaking/`, `/api/join-matchmaking/` | `matchmaking` | `views/matchmaking.py` |
| `/media/<path>` | | `views/media.py` (rate limit, cache headers) |

## Public entry points for other apps

- `skins/selectors.py`: skin cards (`decorate_skins_for_user`), home strips, top skins, a creator's skins and stats, favorites; reads other pages need about players and links (`bonk_players_named`, `account_links_for`, `flash_friend_counts`).
- `skins/services.py`: `code_image(skin_code, kind)`, images for any skin code (players' worn-skin avatars); `wearing`, wearing a skin on a bonk.io account without a browser (BonxBot's `/equip`, ADR 0028).

## Inside the app

- `wearing.py`: `wear(user, link, skin_code, slot)`, the part of Wear that doesn't need a browser: one wear at a time per account, the token from the broker with one refresh if bonk.io refuses it, the bonk.io call, recording the worn skin. Returns a `Refusal` (reconnect, in progress, paused, unavailable, or bonk.io's answer); `views/wear.py` and BonxBot's `/equip` each turn it into their own JSON. Both count against the same per-account `wear_burst` / `wear` limits (`RATE_GROUP`).
- `votes.py`: `cast_vote`, the one way vote counters change (ADR 0014): one vote per person across their group of bonk.io accounts, the latest wins, and a new vote needs bonk.io level 5 (ADR 0023); `group_vote`, `why_cant_vote`; `merge_votes_into_group` when an account joins a group; `recount_votes`, `fix_vote_counts` for `audit_vote_counts`.
- `skin_media.py`: the one writer of skin image files and rows (`save_render`; [skin-images.md](../architecture/skin-images.md)).
- `rerender.py`: `rerender(skin)`, shared by the staff button and `rerender_skins`.
- `skin_import.py`: importing a BonkLeagues skin (upload form, BonxBot); `bonxbot_migration.py`: the one-time BonxBot import behind `import_bonxbot_skins`.
- `submitters.py`: who sent a skin in (`Submission`: upload form, editor, BonxBot), kept apart from who made it (`creator`; `creator_source` says where that name came from), and `backfill_submitters` behind `backfill_skin_submitters` for skins added before submitters were stored.
- Publishing an update (`views/publish.py`, RFC-0005 phase 2): the skin editor can publish over one of your own skins. The skin keeps its id, page, votes and favourites. Its previous name and code become a `SkinVersion` (numbered from 1; only the newest `SkinVersion.KEEP`, 20, are kept; images aren't kept since they can be drawn from the code). `Skin.updated_at` says when. The files are written inside the transaction, so a failed write keeps the old name, code and images; Cloudflare's copies of the images are then purged.
- `drafts.py`: cloud drafts (RFC-0005 2B). A `SkinDraft` is a skin someone is working on in the editor, private to its owner: the editor's own format (`data`, checked field by field by `clean_data`, unknown keys dropped; a shape may carry a `label`, the layer's own name, up to 40 characters), the code it would publish as (`skin_code`, for thumbnails) and the published skin it updates (`published_skin`, only your own). Limits: `MAX_DRAFTS` 50 per account, `KEEP_VERSIONS` 100 per draft. Every save bumps `rev`; a save from an older `rev` (another tab or device) is refused with the stored draft (409) unless forced. A `SkinDraftVersion` is kept like a document's version history: the editor asks for an `auto` version after each burst of edits (one within `AUTO_MIN_GAP`, 2 minutes, of the last auto version refreshes it), a plain save keeps one if the last was `AUTO_VERSION_EVERY` (10 minutes) ago, and Save, Publish and Restore always keep one. `versions_to_drop` thins them: all from the last day, then the newest per hour for a week, then per day, capped at 100. Named versions (`label`, set with POST `…/versions/<n>/`) and Publish versions are never thinned, and nor is the newest. `/api/my-skins/` lists your published skins for the editor's Skins page, each with its linked draft (`draft_id`, the newest). `drafts.unpublished_changes` says whether a draft linked to a published skin differs from it (name or code, however URL-encoded); the Skins page shows such a draft under Published, and under Drafts only while it has unpublished changes (owner, 2026-12-13). Anyone else's draft is a 404.
- `editor_settings.py`: the skin editor's settings that follow an account between browsers (RFC-0005 phase 3). For now one `EditorSettings` row per account holding its recent colours: a list of `#rrggbb`, newest first, up to `MAX_RECENT` (10). The editor POSTs the whole list (`clean_recent_colours` lower-cases it, drops repeats, refuses anything that isn't a hex colour); a new account reads `[]` without a row being made.
- `editing.py`: what an owner can change: the name and one flat list of tags (`tags_of`, `edit`; `labels_with_tags`, also used by Publish for the tags on its form). Tags are `labels.themes/objects/references`; a removed tag leaves whichever list held it, a new one goes into `themes`; `style`, `colors` and the description are left alone (the description is no longer shown or edited).
- `moderation.py`: the staff report queue (`report_queue`, reports grouped by skin) and its three decisions, `dismiss`, `change_creator` (the new name also becomes the owner; `creator_source = staff`) and `delete`. Each one closes all of the skin's open reports in one transaction and records a `ModerationDecision` (who, what, note, the reporters' ids, old and new creator) that outlives a deleted skin, so reporters and creators can be told later. The Django admin's "Mark as resolved" still works but records no decision.
- `svg_sanitizer.py`, `querysets.py` (`Skin.objects`: search, scores, periods), `categories.py`, `skin_code.py`.
- Featured places: category covers, the home strips and the leaderboards use `Skin.objects.without_open_reports()`, so a skin with an unresolved `SkinReport` drops out of them until staff decide on it on the report queue (`/moderation/`, in the account menu for staff). Search and the skin's own page still show it. Category covers are hand-picked in the admin (`CategoryCover`, one skin per category); a category without a pick shows an empty tile. Covers are never picked automatically, because the most upvoted match can be anything (design review 2026-11-09).

## Management commands

`audit_skin_codes`, `audit_vote_counts`, `audit_rate_limits`, `rerender_skins`, `import_bonxbot_skins`, `init_pg_extensions`, and the local seed commands `populate_all` / `populate_skins` (never in production). Step 5.6a removed six finished one-off commands.

## Models

`Skin`, `SkinVote`, `SkinImage`, `SkinReport`, `SkinVersion`, `SkinDraft`, `SkinDraftVersion` (tables `skins_*`). The event log (`UserEvent`) belongs to `accounts` since 5.6c; skins writes to it through `accounts.services.log_event`. The page frame (`base.html`, header, footer, error pages, shared scripts and styles) left `skins` in 5.6d for the project's `templates/` and `static/`; the skin partials (cards, report modal) and the skin pages' own CSS/JS stay here.
