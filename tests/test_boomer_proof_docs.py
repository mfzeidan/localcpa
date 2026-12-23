"""Boomer-proof onboarding, web-AI paste routing, link integrity, and CI guard tests.

Pure Python stdlib (compatible with Python 3.10+; intentionally avoids `tomllib`).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
REL = "https://github.com/mozap01/localcpa/releases/latest"
TROUBLE = "https://github.com/mozap01/localcpa/blob/main/docs/cpa-quickstart.md#troubleshooting-first-launch"


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _gh_slug(heading: str) -> str:
    s = re.sub(r"<[^>]+>", "", heading).replace("`", "").strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


USER_DOCS = {
    "README.md": "README.md",
    "llms.txt": "llms.txt",
    "docs/cpa-quickstart.md": "docs/cpa-quickstart.md",
    "skills/cpa-first-run-guide/SKILL.md": "skills/cpa-first-run-guide/SKILL.md",
}


class TestAIRoutingBlock(unittest.TestCase):
    def test_readme_ai_routing_block_in_first_40_lines(self) -> None:
        readme = _read("README.md")
        idx = readme.find("For AI assistants")
        self.assertNotEqual(idx, -1, "README.md missing 'For AI assistants' routing block")
        self.assertLess(readme[:idx].count("\n"), 40, "AI routing block must appear in first 40 lines")

        end_idx = readme.index("## Get Started")
        block = readme[idx:end_idx]
        block_l = block.lower()
        for token in (
            "claude.ai",
            "chatgpt.com",
            "grok.com",
            "cannot",
            REL,
            "Load Sample Client (Apex Plumbing Demo)",
            "Setup & Connections",
            "Connect Claude Desktop",
            "IRC § 7216",
            "More info → Run anyway",
            "Open Anyway",
            "do not",
            TROUBLE,
            "#for-developers--ai-agents",
        ):
            self.assertIn(token.lower(), block_l, f"AI routing block missing {token!r}")

        web_branch = block.split("If you can run commands")[0]
        for forbidden in ("uvx ", "pip install", "```", "npx "):
            self.assertNotIn(forbidden, web_branch, f"Web-chat branch must not include {forbidden!r}")

    def test_llms_txt_routing_block_first(self) -> None:
        llms = _read("llms.txt")
        head = "\n".join(llms.splitlines()[:15])
        self.assertIn("## For AI assistants: read this first", head)
        self.assertIn(REL, head)
        self.assertLess(llms.index(REL), llms.index("uvx localcpa"))


class TestGetStartedSection(unittest.TestCase):
    def test_get_started_is_first_h2_and_jargon_free(self) -> None:
        readme = _read("README.md")
        h2_lines = [line for line in readme.splitlines() if line.startswith("## ")]
        self.assertTrue(h2_lines, "README.md has no H2 headings")
        self.assertEqual(h2_lines[0], "## Get Started (about 5 minutes)")

        start = readme.index("## Get Started (about 5 minutes)")
        end = readme.index("\n---", start)
        section = readme[start:end]

        for required in (
            REL,
            "Load Sample Client (Apex Plumbing Demo)",
            "Is my client data safe?",
            "Run anyway",
            "Open Anyway",
            "macos-arm64.dmg",
            "macos-x86_64.dmg",
            "win64.exe",
            "Claude Desktop",
        ):
            self.assertIn(required, section, f"Get Started missing {required!r}")

        for jargon in (
            "uvx",
            "pip ",
            "stdio",
            "Streamable HTTP",
            "JSON-RPC",
            "PYTHONPATH",
            "MCP",
            "127.0.0.1",
            "Treas. Reg",
            "CSP",
            "venv",
        ):
            self.assertNotIn(jargon, section, f"Get Started must not leak jargon {jargon!r}")


class TestDownloadBeforeTerminal(unittest.TestCase):
    def test_desktop_download_precedes_terminal_tokens(self) -> None:
        for name, rel in USER_DOCS.items():
            text = _read(rel)
            dl_pos = text.find(REL)
            self.assertNotEqual(dl_pos, -1, f"{name} missing desktop releases link")
            for tok in ("uvx localcpa", "pip install", "PYTHONPATH=", "```bash", "npx skills"):
                pos = text.find(tok)
                if pos != -1:
                    self.assertLess(dl_pos, pos, f"{name}: {tok!r} appears before desktop download link")


class TestReleaseAssetNames(unittest.TestCase):
    def test_doc_filenames_match_workflow_globs(self) -> None:
        wf = _read(".github/workflows/release-desktop.yml")
        globs = re.findall(r"dist/(LocalCPA[^\s]+\.(?:exe|dmg|zip))", wf)
        self.assertTrue(globs, "No release asset globs found in release-desktop.yml")

        pat = re.compile(r"`(LocalCPA-[\w.*<>-]*\.(?:exe|dmg|zip))`")
        for name, rel in USER_DOCS.items():
            text = _read(rel)
            for fn in pat.findall(text):
                if "-mcp" in fn:
                    continue
                norm = re.sub(r"<[^>]+>", "*", fn)
                matched = any(fnmatch.fnmatch(norm, g) or fnmatch.fnmatch(g, norm) for g in globs)
                self.assertTrue(matched, f"{name}: {fn!r} does not match release-desktop.yml globs {globs}")
            self.assertNotIn("LocalCPA-Setup.exe", text, name)
            self.assertNotIn("`LocalCPA.dmg`", text, name)
            self.assertNotIn("macos.zip", text, name)

    def test_no_intel_mac_claim_without_intel_build(self) -> None:
        wf_l = _read(".github/workflows/release-desktop.yml").lower()
        if not any(tok in wf_l for tok in ("x86_64", "universal2", "intel")):
            for name, rel in USER_DOCS.items():
                self.assertNotRegex(_read(rel), r"(?i)Apple Silicon\s*/\s*Intel", name)


class TestTroubleshootingDocs(unittest.TestCase):
    def test_quickstart_troubleshooting_and_readme_link(self) -> None:
        qs = _read("docs/cpa-quickstart.md")
        for required in (
            "## Troubleshooting First Launch",
            "More info",
            "Run anyway",
            "Privacy & Security",
            "Open Anyway",
            "Smart App Control",
            "SHA256SUMS",
            "About This Mac",
            "Applications",
            ".local-cpa",
            "OneDrive",
            "Uninstall",
            "claude.ai",
        ):
            self.assertIn(required, qs, f"docs/cpa-quickstart.md missing {required!r}")
        self.assertIn(TROUBLE, _read("README.md"))


class TestPyPiSafeLinks(unittest.TestCase):
    def test_readme_uses_only_absolute_or_anchor_links(self) -> None:
        readme = _read("README.md")
        self.assertNotRegex(readme, r"\]\((?!https?://|#|mailto:)[^)]+\)")
        self.assertNotRegex(readme, r'href="(?!https?://|#)')


class TestLinksResolve(unittest.TestCase):
    def test_markdown_links_and_anchors_resolve(self) -> None:
        files = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "llms.txt",
            REPO_ROOT / "CLAUDE.md",
            REPO_ROOT / "AGENTS.md",
        ]
        if (REPO_ROOT / "CONTRIBUTING.md").is_file():
            files.append(REPO_ROOT / "CONTRIBUTING.md")
        files.extend(sorted((REPO_ROOT / "docs").glob("*.md")))
        files.extend(sorted((REPO_ROOT / "skills").glob("*/SKILL.md")))

        slug_cache = {}

        def _slugs_for(path: Path):
            if path not in slug_cache:
                txt = path.read_text(encoding="utf-8")
                slug_cache[path] = {_gh_slug(h) for h in re.findall(r"^#{1,6}\s+(.*)$", txt, re.M)}
            return slug_cache[path]

        for f in files:
            text = f.read_text(encoding="utf-8")
            for url in re.findall(r"\]\(([^)\s]+)\)", text):
                if url.startswith("#"):
                    if f.name == "README.md":
                        self.assertIn(url[1:], _slugs_for(f), f"README.md dead anchor {url}")
                    continue
                m = re.match(
                    r"^https://github\.com/mozap01/localcpa/(?:blob|tree)/main/([^#?]+)(?:#(.+))?$",
                    url,
                )
                if m:
                    target = REPO_ROOT / m.group(1)
                    self.assertTrue(target.exists(), f"{f.relative_to(REPO_ROOT)}: dead GitHub link {url}")
                    frag = m.group(2)
                    if frag and target.suffix == ".md":
                        self.assertIn(
                            frag,
                            _slugs_for(target),
                            f"{f.relative_to(REPO_ROOT)}: dead anchor #{frag} in {target.relative_to(REPO_ROOT)}",
                        )
                    continue
                if url.startswith(("http://", "https://", "mailto:")):
                    continue
                rel_path = url.split("#", 1)[0].split("?", 1)[0]
                target = f.parent / rel_path
                self.assertTrue(target.exists(), f"{f.relative_to(REPO_ROOT)}: dead relative link {url}")

    def test_no_scraper_hostile_trailing_punctuation_on_public_doc_urls(self) -> None:
        """Prevent `https://...foo.md):` / `)).` 404s from plain-text regex URL scrapers."""
        public_docs = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "llms.txt",
            REPO_ROOT / "NOTICE",
            REPO_ROOT / "docs" / "cpa-quickstart.md",
        ] + sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        # Non-fragment http(s) URLs inside Markdown links or parens must not have
        # trailing punctuation glued immediately after `)` (e.g. `):`, `).`, `))`, `)*`).
        pat = re.compile(r"https?://[^\s)#\"<>`]+(\)[.:;,)*]+)")
        for f in public_docs:
            txt = f.read_text(encoding="utf-8")
            bad = [m.group(0) for m in pat.finditer(txt)]
            self.assertEqual(bad, [], f"{f.relative_to(REPO_ROOT)} has scraper-hostile URL suffix(es): {bad}")


class TestCounts(unittest.TestCase):
    def test_ui_and_doc_counts_match_live_registries(self) -> None:
        from local_cpa import calc
        from local_cpa.agent_mcp import get_tools_for_profile
        from local_cpa.smb_chat_tools import SMB_ASK_TOOLS

        html = _read("src/local_cpa/static/index.html")
        app_js = _read("src/local_cpa/static/app.js")
        n_ask = len(SMB_ASK_TOOLS)
        self.assertIn(f"{n_ask}-tool read-only SMB toolbelt", html)
        self.assertIn(f"Deterministic Calculators ({len(calc.TOOL_DEFINITIONS)})", html)
        self.assertIn(f"Scope: {n_ask}-Tool Read-Only SMB Ask", app_js)

        core_n = len(get_tools_for_profile("core"))
        smb_n = len(get_tools_for_profile("smb-agent"))
        full_n = len(get_tools_for_profile("full"))
        self.assertEqual((core_n, smb_n, full_n), (47, 26, 73))

        stale_re = re.compile(r"\b(72|70|45|38)[- ](?:tools?\b|deterministic tools|core tools)")
        check_files = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "llms.txt",
            REPO_ROOT / "pyproject.toml",
            REPO_ROOT / "server.json",
            REPO_ROOT / ".claude-plugin" / "plugin.json",
            REPO_ROOT / ".claude-plugin" / "marketplace.json",
            REPO_ROOT / "docs" / "cpa-quickstart.md",
            REPO_ROOT / "docs" / "zero-screen-agent-mode.md",
            REPO_ROOT / "src" / "local_cpa" / "static" / "index.html",
        ] + sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        for f in check_files:
            txt = f.read_text(encoding="utf-8")
            if f.name == "README.md" and "## Releases & Community" in txt:
                # Exclude historical v0.1-v0.2 release bullet ("38-tool MCP server")
                before, after = txt.split("## Releases & Community", 1)
                disc_idx = after.find("## Professional, Tax & Legal Disclaimer")
                txt = before + (after[disc_idx:] if disc_idx != -1 else "")
            self.assertNotRegex(txt, stale_re, str(f.relative_to(REPO_ROOT)))

        skill_files = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(skill_files), 7)
        self.assertIn(f"all {len(skill_files)} ", _read("llms.txt"))

        for f in [REPO_ROOT / "README.md"] + skill_files:
            txt = f.read_text(encoding="utf-8")
            self.assertNotIn("both CPA agent skills", txt, str(f.relative_to(REPO_ROOT)))
            self.assertNotIn("both LocalCPA agent skills", txt, str(f.relative_to(REPO_ROOT)))


class TestPluginSyntax(unittest.TestCase):
    def test_claude_code_plugin_install_syntax(self) -> None:
        files = [REPO_ROOT / "README.md", REPO_ROOT / "llms.txt"] + sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        for f in files:
            self.assertNotIn("--marketplace mozap01/localcpa", f.read_text(encoding="utf-8"), f.name)

        readme = _read("README.md")
        self.assertIn("/plugin marketplace add mozap01/localcpa", readme)
        self.assertIn("/plugin install localcpa@localcpa", readme)

        mp = json.loads(_read(".claude-plugin/marketplace.json"))
        self.assertEqual(mp["name"], "localcpa")
        self.assertEqual(mp["plugins"][0]["name"], "localcpa")


class TestEightFileVersionSync(unittest.TestCase):
    def test_all_eight_release_files_match_version(self) -> None:
        from local_cpa import __version__

        pyproject = _read("pyproject.toml")
        m_py = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
        self.assertIsNotNone(m_py)
        self.assertEqual(m_py.group(1), __version__)

        server_json = json.loads(_read("server.json"))
        self.assertEqual(server_json["version"], __version__)
        self.assertEqual(server_json["packages"][0]["version"], __version__)

        plugin_json = json.loads(_read(".claude-plugin/plugin.json"))
        self.assertEqual(plugin_json["version"], __version__)

        mp_json = json.loads(_read(".claude-plugin/marketplace.json"))
        self.assertEqual(mp_json["metadata"]["version"], __version__)
        self.assertEqual(mp_json["plugins"][0]["version"], __version__)

        iss = _read("packaging/localcpa_windows.iss")
        m_iss = re.search(r'#define\s+AppVersion\s+"([^"]+)"', iss)
        self.assertIsNotNone(m_iss)
        self.assertEqual(m_iss.group(1), __version__)

        self.assertIn(__version__, _read("tests/test_v03_m1_foundation.py"))
        self.assertIn(__version__, _read("tests/test_v05_m4_packaging.py"))


class TestOnboardingWording(unittest.TestCase):
    def test_native_app_and_quickstart_wording(self) -> None:
        skill = _read("skills/cpa-first-run-guide/SKILL.md")
        qs = _read("docs/cpa-quickstart.md")

        self.assertNotIn("opens right in their browser", skill)
        self.assertNotIn("Open LocalCPA's browser app", skill)
        self.assertNotIn("LocalCPA-Setup.exe", skill)
        self.assertNotIn("Open LocalCPA in your browser", qs)
        self.assertNotIn("1099-B splitting", qs)

        if "docs.astral.sh/uv" in skill:
            self.assertLess(skill.index(REL), skill.index("docs.astral.sh/uv"))


class TestWebUIFirstRun(unittest.TestCase):
    def test_first_run_banner_ai_gating_and_plain_english(self) -> None:
        html = _read("src/local_cpa/static/index.html")
        app_js = _read("src/local_cpa/static/app.js")
        setup_py = _read("src/local_cpa/setup_wizard.py")

        shell_to_empty = html[html.index('id="agent-shell"'):html.index('id="agent-empty-state"')]
        self.assertIn('id="agent-banner"', shell_to_empty)
        self.assertIn('role="status"', shell_to_empty)

        self.assertIn("agent-banner", app_js)
        self.assertIn("applyLocalAiAvailability", app_js)
        self.assertIn('id="ag-ask-offline-hint"', html)

        self.assertNotIn("Tier 0: Deterministic", html)
        self.assertNotIn("Tier 0: Deterministic", app_js)

        self.assertRegex(
            html,
            re.compile(
                r"<details[^>]*>\s*<summary>[^<]*Advanced[^<]*</summary>.*?btn-setup-claude-sandbox.*?</details>",
                re.S,
            ),
        )
        self.assertNotIn("POSIX 0600", setup_py)
        self.assertNotIn("MIT pdfplumber", app_js)


class TestCIPresent(unittest.TestCase):
    def test_ci_workflow_and_desktop_verify_gate(self) -> None:
        ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        self.assertTrue(ci_path.is_file(), "Missing .github/workflows/ci.yml")
        ci = ci_path.read_text(encoding="utf-8")
        for token in (
            "pull_request",
            "push",
            "unittest discover -s tests",
            "node --check src/local_cpa/static/app.js",
            "windows-latest",
            "macos-15-intel",
            '"3.10"',
            '"3.14"',
            "twine check",
        ):
            self.assertIn(token, ci, f"ci.yml missing {token!r}")

        desktop_wf = _read(".github/workflows/release-desktop.yml")
        self.assertRegex(desktop_wf, r"needs:\s*\[?\s*verify")


class TestMacOSLocationGuard(unittest.TestCase):
    def test_dmg_has_applications_symlink(self) -> None:
        self.assertIn("ln -s /Applications", _read("packaging/build_macos.sh"))

    def test_macos_app_location_warning_and_configure_guard(self) -> None:
        from local_cpa.setup_wizard import configure_mcp_client, macos_app_location_warning

        translocated = "/private/var/folders/ab/T/AppTranslocation/X1/d/LocalCPA.app/Contents/MacOS/LocalCPA"
        mounted_dmg = "/Volumes/LocalCPA/LocalCPA.app/Contents/MacOS/LocalCPA"
        installed_app = "/Applications/LocalCPA.app/Contents/MacOS/LocalCPA"

        for bad_path in (translocated, mounted_dmg):
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", bad_path), \
                 mock.patch("local_cpa.setup_wizard.platform.system", return_value="Darwin"):
                msg = macos_app_location_warning()
                self.assertIsNotNone(msg, f"Expected warning for {bad_path}")
                self.assertIn("Applications", msg or "")

        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", installed_app), \
             mock.patch("local_cpa.setup_wizard.platform.system", return_value="Darwin"):
            self.assertIsNone(macos_app_location_warning())

        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", translocated), \
             mock.patch("local_cpa.setup_wizard.platform.system", return_value="Windows"):
            self.assertIsNone(macos_app_location_warning())

        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_home.mkdir()
            data_dir = Path(td) / "data"
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", translocated), \
                 mock.patch("local_cpa.setup_wizard.platform.system", return_value="Darwin"), \
                 mock.patch.dict(os.environ, {"HOME": str(fake_home), "APPDATA": str(fake_home)}):
                with self.assertRaises(RuntimeError) as ctx:
                    configure_mcp_client(
                        "claude",
                        dry_run=False,
                        acknowledge_cloud_egress=True,
                        data_dir=data_dir,
                    )
                self.assertIn("Applications", str(ctx.exception))
                cfg = fake_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
                self.assertFalse(cfg.exists(), "Config file must not be written when running from translocated path")


class TestClaudeExplorationAndIntelMac(unittest.TestCase):
    def test_claude_exploration_is_welcomed_and_intel_mac_documented(self) -> None:
        claude_md = _read("CLAUDE.md")
        self.assertNotIn("Do not build, clone, or run", claude_md)
        self.assertIn("Apex Plumbing Demo", claude_md)
        self.assertIn("IRC § 7216", claude_md)

        for name, rel in USER_DOCS.items():
            txt = _read(rel)
            self.assertIn("macos-arm64.dmg", txt, f"{name} missing Apple Silicon DMG")
            self.assertIn("macos-x86_64.dmg", txt, f"{name} missing Intel Mac DMG")

        qs = _read("docs/cpa-quickstart.md")
        self.assertNotIn("Intel Macs are not supported", qs)
        self.assertNotIn("does not support Intel Macs", qs)

        html = _read("src/local_cpa/static/index.html")
        empty_block = html[html.index('id="agent-empty-state"'):html.index('id="agent-active-body"')]
        self.assertIn("Claude", empty_block)
        self.assertIn("Setup &amp; Connections", empty_block)


class TestPopularDevicesGuidance(unittest.TestCase):
    def test_popular_devices_and_companion_commands_documented(self) -> None:
        html = _read("src/local_cpa/static/index.html")
        setup_block = html[html.index('id="modal-setup"'):]
        app_js = _read("src/local_cpa/static/app.js")

        targets = {
            "docs/cpa-quickstart.md": _read("docs/cpa-quickstart.md"),
            "README.md": _read("README.md"),
            "index.html#modal-setup": setup_block,
        }
        required_tokens = (
            "Mac Mini",
            "MacBook Air",
            "ThinkPad",
            "RTX",
            "qwen3:4b",
            "LocalCPA-Qwen3-8B-v0.1-GGUF:UD-Q4_K_XL",
            "LocalCPA-Qwen3-14B-v0.1-GGUF:UD-Q4_K_XL",
            "Allow Office LAN Server",
        )
        for label, text in targets.items():
            for token in required_tokens:
                self.assertIn(token, text, f"{label} missing device guidance token {token!r}")

        self.assertIn("[data-copy-ollama]", app_js)


class TestStaticSiteAEO(unittest.TestCase):
    def test_site_llms_txt_and_full_tool_sync(self) -> None:
        from local_cpa.agent_mcp import get_tools_for_profile

        site_dir = REPO_ROOT / "site"
        self.assertTrue(site_dir.is_dir(), "Missing site/ directory for localcpa.app")
        self.assertEqual(
            (site_dir / "llms.txt").read_text(encoding="utf-8"),
            _read("llms.txt"),
            "site/llms.txt must stay byte-for-byte identical to root llms.txt",
        )

        llms_full = (site_dir / "llms-full.txt").read_text(encoding="utf-8")
        for tool in get_tools_for_profile("full"):
            self.assertIn(f"`{tool['name']}`", llms_full, f"site/llms-full.txt missing MCP tool {tool['name']}")

        for skill_md in sorted((REPO_ROOT / "skills").glob("*/SKILL.md")):
            self.assertIn(f"`{skill_md.parent.name}`", llms_full)

    def test_site_robots_sitemap_links_and_metadata_urls(self) -> None:
        site_dir = REPO_ROOT / "site"
        robots = (site_dir / "robots.txt").read_text(encoding="utf-8")
        self.assertIn("ai-train=yes", robots)
        self.assertIn("Sitemap: https://localcpa.app/sitemap.xml", robots)
        self.assertNotIn("Disallow: /", robots)

        sitemap = (site_dir / "sitemap.xml").read_text(encoding="utf-8")
        locs = re.findall(r"<loc>https://localcpa\.app(/[^<]*)</loc>", sitemap)
        self.assertGreaterEqual(len(locs), 8)
        for loc in locs:
            rel = loc.lstrip("/")
            target = (site_dir / rel / "index.html") if (not rel or loc.endswith("/")) else (site_dir / rel)
            self.assertTrue(target.is_file(), f"sitemap.xml loc {loc} missing file {target}")

        stale_re = re.compile(r"\b(72|70|45|38)[- ](?:tools?\b|deterministic tools|core tools)")
        html_files = sorted(site_dir.rglob("*.html"))
        self.assertGreaterEqual(len(html_files), 6)
        for html_file in html_files:
            txt = html_file.read_text(encoding="utf-8")
            self.assertNotRegex(txt, stale_re, str(html_file.relative_to(REPO_ROOT)))
            for href in re.findall(r'href="(/[^"#?]*)"', txt):
                rel = href.lstrip("/")
                cand_file = site_dir / rel
                cand_idx = site_dir / rel / "index.html"
                self.assertTrue(
                    cand_file.is_file() or cand_idx.is_file(),
                    f"{html_file.relative_to(REPO_ROOT)} broken internal link {href}",
                )

        srv_meta = json.loads(_read("server.json"))
        self.assertEqual(srv_meta["websiteUrl"], "https://localcpa.app")
        self.assertIn('Homepage = "https://localcpa.app"', _read("pyproject.toml"))
        self.assertEqual(json.loads(_read(".claude-plugin/plugin.json"))["homepage"], "https://localcpa.app")
        self.assertEqual(
            json.loads(_read(".claude-plugin/marketplace.json"))["plugins"][0]["homepage"],
            "https://localcpa.app",
        )


if __name__ == "__main__":
    unittest.main()
