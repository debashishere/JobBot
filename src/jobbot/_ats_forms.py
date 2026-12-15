"""Shared DOM inspection and field-population helpers for ATS Submitter adapters."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
import re
from typing import Any

from jobbot.models import SubmissionMode
from jobbot.profile import CandidateIdentity, resolve_screening_question
from jobbot.submission import ATSSubmissionResult, ATSSubmissionStatus, SubmissionRequest

logger = logging.getLogger(__name__)


def _log_wait_error(context: str, exc: Exception) -> None:
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower() or "timeout" in str(exc).lower():
        logger.debug("%s timed out: %s", context, exc)
    else:
        logger.warning("%s failed unexpectedly: %s", context, exc, exc_info=True)


_WHITESPACE_RE = re.compile(r"\s+")
_FIRST_NAME_RE = re.compile(r"\bfirst\s*name\b", re.IGNORECASE)
_LAST_NAME_RE = re.compile(r"\blast\s*name\b", re.IGNORECASE)
_FULL_NAME_RE = re.compile(r"\bfull\s*name\b|^name$", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\be-?mail\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"\bphone\b|\bmobile\b", re.IGNORECASE)
_LOCATION_RE = re.compile(r"\blocation\b|\bcity\b", re.IGNORECASE)
_LOCATION_EXCLUSION_RE = re.compile(
    r"\b(?:preferred|office|work|desired|job|relocat\w*)\b",
    re.IGNORECASE,
)
_LINKEDIN_RE = re.compile(r"\blinked\s*in\b", re.IGNORECASE)
_GITHUB_RE = re.compile(r"\bgit\s*hub\b", re.IGNORECASE)
_PORTFOLIO_RE = re.compile(
    r"\bportfolio\b|\bwebsite\b|\bpersonal\s*(?:site|url)\b",
    re.IGNORECASE,
)
_WEBSITE_EXCLUSION_RE = re.compile(
    r"\b(?:company|employer|organization|business|client|referr\w*)\b",
    re.IGNORECASE,
)
_THIRD_PARTY_QUALIFIER_RE = re.compile(
    r"\b(?:referr\w*|reference|manager|supervisor|emergency|company|employer)\b",
    re.IGNORECASE,
)
_OTHER_URL_RE = re.compile(r"\bother\s*(?:url|website|link)\b|^other$", re.IGNORECASE)
_RESUME_RE = re.compile(r"\bresume\b|\bcv\b", re.IGNORECASE)
_COVER_LETTER_RE = re.compile(r"\bcover\s*letter\b", re.IGNORECASE)

_TRUTHY_ANSWERS = frozenset({"yes", "true", "1", "y", "agree", "checked"})
_FALSY_ANSWERS = frozenset({"no", "false", "0", "n", "disagree", "unchecked"})
_EEO_DECLINE_ALIASES = (
    "decline to self-identify",
    "decline to self identify",
    "i don't wish to answer",
    "i do not wish to answer",
    "prefer not to say",
    "prefer not to answer",
)

DETECT_BLOCKER_JS = """() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    return el.getClientRects().length > 0;
  };
  const captchaSelectors = [
    ".g-recaptcha",
    ".h-captcha",
    ".cf-turnstile",
    "[data-sitekey]",
    "iframe[src*='recaptcha']",
    "iframe[src*='hcaptcha']",
    "iframe[src*='challenges.cloudflare.com']",
  ];
  for (const sel of captchaSelectors) {
    const node = document.querySelector(sel);
    if (node && (isVisible(node) || node.hasAttribute("data-sitekey"))) {
      return "captcha_detected";
    }
  }
  const verifyField = document.querySelector(
    "#security_code, input[name*='security_code'], input[name*='verification_code']"
  );
  if (verifyField && isVisible(verifyField)) {
    return "verification_prompt";
  }
  const bodyText = (document.body?.innerText || "").toLowerCase();
  if (
    /verification code|security code sent to|enter the code sent|verify your identity/.test(
      bodyText
    )
  ) {
    return "verification_prompt";
  }
  return null;
}"""

INSPECT_OUTCOME_JS = """() => {
  const clean = (text) => (text || "").replace(/\\s+/g, " ").trim();
  const confirmationSelectors = [
    "#application_confirmation",
    "#application-confirmation",
    ".application-confirmation",
    ".ashby-application-form-success",
    "[data-testid='application-confirmation']",
    "[data-qa='confirmation']",
    ".confirmation",
  ];
  for (const sel of confirmationSelectors) {
    const el = document.querySelector(sel);
    if (el) {
      return { kind: "confirmed", text: clean(el.innerText || el.textContent) };
    }
  }
  const errorSelectors = [
    ".application-error",
    ".ashby-application-form-error",
    ".ashby-application-form-field-error",
    ".flash-error",
    "[role='alert']",
    ".error-message",
    ".field-error",
    ".field_with_errors",
    ".invalid-feedback",
  ];
  const errors = [];
  for (const sel of errorSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      const txt = clean(el.innerText || el.textContent);
      if (txt && !errors.includes(txt)) errors.push(txt);
    }
  }
  if (errors.length > 0) {
    return { kind: "error", text: errors.join("; ") };
  }
  const bodyText = clean(document.body?.innerText || "");
  if (
    /thank you for applying|application (?:has been |was )?(?:submitted|received)|we have received your application/i.test(
      bodyText
    )
  ) {
    return { kind: "confirmed", text: bodyText };
  }
  return { kind: "unknown", text: "" };
}"""


def build_discover_controls_js(form_selectors: str) -> str:
    """Build browser-side control discovery JS scoped to ATS form selectors."""
    return f"""() => {{
  const clean = (text) => (text || "").replace(/\\s+/g, " ").trim();
  const stripRequiredMark = (text) => clean(text).replace(/[*✱]+$/g, "").trim();
  const isVisible = (el) => {{
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    return el.getClientRects().length > 0;
  }};
  const containerSelector = "fieldset, .application-question, .ashby-application-form-field-entry, .field";
  const closestContainer = (el) =>
    el.closest(containerSelector) || el.closest("[class*='field']:not(.application-field)") || el.closest("[class*='field']");
  const labelFor = (el) => {{
    if (el.id) {{
      const explicit = document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
      if (explicit) return clean(explicit.innerText || explicit.textContent);
    }}
    const wrapped = el.closest("label");
    if (wrapped) return clean(wrapped.innerText || wrapped.textContent);
    const ariaLabelledBy = el.getAttribute("aria-labelledby");
    if (ariaLabelledBy) {{
      const parts = ariaLabelledBy.split(/\\s+/).map((id) => {{
        const target = document.getElementById(id);
        return target ? clean(target.innerText || target.textContent) : "";
      }}).filter(Boolean);
      if (parts.length) return parts.join(" ");
    }}
    const ariaLabel = el.getAttribute("aria-label");
    if (ariaLabel) return clean(ariaLabel);
    const fieldContainer = closestContainer(el);
    if (fieldContainer) {{
      const label = fieldContainer.querySelector(".application-label, .ashby-application-form-question-title, legend, label");
      if (label) return clean(label.innerText || label.textContent);
    }}
    return "";
  }};
  const groupLabelForRadio = (el) => {{
    const fieldset = el.closest("fieldset");
    if (fieldset) {{
      const legend = fieldset.querySelector("legend");
      if (legend) return clean(legend.innerText || legend.textContent);
    }}
    const container = closestContainer(el);
    if (container) {{
      const heading = container.querySelector(".application-label, .ashby-application-form-question-title, legend, label:not(:has(input))");
      if (heading) return clean(heading.innerText || heading.textContent);
    }}
    return labelFor(el);
  }};
  const hasRequiredMarker = (el, rawLabel) => {{
    if (el.required || el.getAttribute("aria-required") === "true") return true;
    if (rawLabel.endsWith("*") || rawLabel.endsWith("✱")) return true;
    const container = closestContainer(el);
    if (container && container.querySelector(".asterisk, .required, .ashby-application-form-required-indicator")) return true;
    return false;
  }};

  const form = document.querySelector({form_selectors!r}) || document.body;
  const elements = Array.from(form.querySelectorAll("input, textarea, select, [role='combobox']"));
  const controls = [];
  const radioGroups = new Map();
  window.__jobbotIdx = window.__jobbotIdx || 0;

  for (const el of elements) {{
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute("role") || "").toLowerCase();
    let type = tag === "input" ? (el.getAttribute("type") || "text").toLowerCase() : tag;
    if (role === "combobox" && tag !== "input" && tag !== "select" && tag !== "textarea") {{
      type = "combobox";
    }}
    if (["hidden", "submit", "button", "reset", "image"].includes(type)) continue;
    if (type !== "file" && !isVisible(el)) continue;
    if (type === "file") {{
      const container = el.closest(".application-question, .field, [class*='field'], div") || el.parentElement;
      if (container && window.getComputedStyle(container).display === "none") continue;
    }}

    let token = el.getAttribute("data-jobbot-idx");
    if (!token) {{
      token = `jb-${{window.__jobbotIdx++}}`;
      el.setAttribute("data-jobbot-idx", token);
    }}
    const selector = `[data-jobbot-idx="${{token}}"]`;

    if (type === "radio") {{
      const groupKey = el.getAttribute("name") || token;
      let group = radioGroups.get(groupKey);
      if (!group) {{
        const rawGroupLabel = groupLabelForRadio(el);
        group = {{
          selector,
          tag: "radio",
          type: "radio",
          id: el.id || "",
          name: el.getAttribute("name") || "",
          label: stripRequiredMark(rawGroupLabel),
          required: hasRequiredMarker(el, rawGroupLabel),
          hasValue: false,
          options: [],
        }};
        radioGroups.set(groupKey, group);
        controls.push(group);
      }}
      if (el.checked) group.hasValue = true;
      if (el.required || el.getAttribute("aria-required") === "true") group.required = true;
      group.options.push({{
        selector,
        value: el.value || "",
        text: stripRequiredMark(labelFor(el)),
      }});
      continue;
    }}

    const rawLabel = labelFor(el);
    let options = [];
    if (tag === "select") {{
      options = Array.from(el.options).map((opt) => ({{
        value: opt.value || "",
        text: clean(opt.textContent || opt.label || ""),
      }}));
    }} else if (type === "combobox") {{
      const listboxId = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
      const listbox = listboxId ? document.getElementById(listboxId) : null;
      if (listbox) {{
        options = Array.from(listbox.querySelectorAll("[role='option']")).map((opt) => ({{
          value: opt.getAttribute("data-value") || opt.getAttribute("value") || clean(opt.innerText || opt.textContent),
          text: clean(opt.innerText || opt.textContent),
        }}));
      }}
    }}

    let hasValue = false;
    if (type === "checkbox") {{
      hasValue = Boolean(el.checked);
    }} else if (type === "file") {{
      hasValue = Boolean(el.files && el.files.length > 0);
    }} else if (tag === "select") {{
      const selectedOpt = el.options[el.selectedIndex];
      const selectedVal = (el.value || "").trim();
      const selectedText = selectedOpt ? clean(selectedOpt.textContent || selectedOpt.label || "") : "";
      const isPlaceholder = !selectedVal
        || (selectedOpt && selectedOpt.disabled)
        || (el.selectedIndex === 0 && /^(?:--|select\\b|choose\\b|please select\\b|pick\\b)/i.test(selectedText));
      hasValue = Boolean(selectedVal) && !isPlaceholder;
    }} else if (type === "combobox") {{
      const valText = clean(el.getAttribute("data-value") || el.innerText || el.textContent || "");
      const isPlaceholder = !valText || /^(?:--|select\\b|choose\\b|please select\\b|pick\\b)/i.test(valText);
      hasValue = !isPlaceholder;
    }} else {{
      hasValue = Boolean((el.value || "").trim());
    }}

    controls.push({{
      selector,
      tag,
      type,
      id: el.id || "",
      name: el.getAttribute("name") || "",
      label: stripRequiredMark(rawLabel),
      required: hasRequiredMarker(el, rawLabel),
      hasValue,
      options,
    }});
  }}
  return controls;
}}"""


def split_full_name(full_name: str) -> tuple[str, str]:
    """Split a candidate's full name into first and last parts."""
    parts = _WHITESPACE_RE.split(full_name.strip())
    if not parts or not parts[0]:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def resolve_identity_text(identity: CandidateIdentity, control: dict[str, Any]) -> str | None:
    """Map an input control to a CandidateIdentity field or link when recognizable."""
    label = control.get("label", "")
    field_id = control.get("id", "")
    field_name = control.get("name", "")
    first_name, last_name = split_full_name(identity.full_name)

    combined_id_name_label = f"{label} {field_id} {field_name}"
    is_third_party_label = bool(_THIRD_PARTY_QUALIFIER_RE.search(label))
    if (
        field_id == "first_name"
        or "first_name" in field_name
        or (not is_third_party_label and _FIRST_NAME_RE.search(label))
    ):
        return first_name
    if (
        field_id == "last_name"
        or "last_name" in field_name
        or (not is_third_party_label and _LAST_NAME_RE.search(label))
    ):
        return last_name
    if (
        field_name in {"name", "full_name", "_systemfield_name"}
        or field_id == "_systemfield_name"
        or (not is_third_party_label and _FULL_NAME_RE.search(label))
    ):
        return identity.full_name
    if (
        field_id in {"email", "_systemfield_email"}
        or "[email]" in field_name
        or field_name in {"email", "_systemfield_email"}
        or (
            not is_third_party_label
            and (control.get("type") == "email" or _EMAIL_RE.search(label))
        )
    ):
        return identity.email
    if (
        field_id in {"phone", "_systemfield_phone"}
        or "[phone]" in field_name
        or field_name in {"phone", "_systemfield_phone"}
        or (
            not is_third_party_label
            and (control.get("type") == "tel" or _PHONE_RE.search(label))
        )
    ):
        return identity.phone
    if not _LOCATION_EXCLUSION_RE.search(combined_id_name_label) and (
        field_id in {"job_application_location", "_systemfield_location"}
        or "[location]" in field_name
        or field_name in {"location", "_systemfield_location"}
        or _LOCATION_RE.search(label)
    ):
        return identity.location
    if (
        _LINKEDIN_RE.search(label)
        or "linkedin" in field_id.lower()
        or "linkedin" in field_name.lower()
    ):
        return identity.linkedin_url
    if (
        _GITHUB_RE.search(label)
        or "github" in field_id.lower()
        or "github" in field_name.lower()
    ):
        return identity.github_url
    if (
        "urls[other]" in field_name.lower()
        or _OTHER_URL_RE.search(label)
    ):
        return identity.other_links[0] if identity.other_links else None
    if not _WEBSITE_EXCLUSION_RE.search(combined_id_name_label) and (
        _PORTFOLIO_RE.search(label)
        or "portfolio" in field_id.lower()
        or "portfolio" in field_name.lower()
        or "website" in field_id.lower()
    ):
        return identity.portfolio_url
    return None


def resolve_file_upload(request: SubmissionRequest, control: dict[str, Any]) -> Path | None:
    """Resolve resume or cover-letter PDF upload path for a file input control."""
    label = control.get("label", "")
    field_id = control.get("id", "").lower()
    field_name = control.get("name", "").lower()
    combined = f"{field_id} {field_name} {label}"
    if _RESUME_RE.search(combined):
        return request.tailored_package.resume_pdf_path
    if _COVER_LETTER_RE.search(combined):
        cover_pdf = request.tailored_package.cover_letter_pdf_path
        return cover_pdf if cover_pdf.is_file() else None
    return None


def is_cover_letter_textarea(control: dict[str, Any]) -> bool:
    """Return True if a textarea control represents a cover letter field."""
    if control.get("type") != "textarea":
        return False
    combined = f"{control.get('id', '')} {control.get('name', '')} {control.get('label', '')}"
    return bool(_COVER_LETTER_RE.search(combined))


def read_cover_letter_text(request: SubmissionRequest) -> str | None:
    """Read non-empty tailored cover_letter.txt contents when available."""
    txt_path = request.tailored_package.cover_letter_txt_path
    if not txt_path.is_file():
        return None
    text = txt_path.read_text(encoding="utf-8").strip()
    return text or None


def match_option(options: list[dict[str, Any]], answer: str) -> dict[str, Any] | None:
    """Match a screening answer against select or radio option texts/values."""
    target = answer.strip().lower()
    if not target:
        return None
    candidates = [target]
    if "decline" in target:
        candidates.extend(_EEO_DECLINE_ALIASES)

    for candidate in candidates:
        for opt in options:
            if opt.get("text", "").strip().lower() == candidate:
                return opt
        for opt in options:
            if opt.get("value", "").strip().lower() == candidate:
                return opt
    for candidate in candidates:
        use_anchored_prefix = " " not in candidate and len(candidate) <= 3
        pattern = re.compile(
            rf"^{re.escape(candidate)}(?:\s*[,.:;\-(]|$)"
            if use_anchored_prefix
            else rf"(?<!\w){re.escape(candidate)}(?!\w)"
        )
        for opt in options:
            text_lower = opt.get("text", "").strip().lower()
            if text_lower and pattern.search(text_lower):
                return opt
    return None


async def apply_screening_answer(page: Any, control: dict[str, Any], answer: str) -> bool:
    """Populate a single text, select, radio, or checkbox control with a screening answer."""
    control_type = control["type"]
    selector = control["selector"]
    if control_type in {"text", "email", "tel", "url", "number", "textarea"}:
        await page.locator(selector).fill(answer)
        return True
    if control_type == "select":
        matched = match_option(control.get("options", []), answer)
        if matched is None:
            return False
        await page.locator(selector).select_option(value=matched["value"])
        return True
    if control_type == "radio":
        matched = match_option(control.get("options", []), answer)
        if matched is None:
            return False
        await page.locator(matched["selector"]).check()
        return True
    if control_type == "combobox":
        await page.locator(selector).click()
        options = list(control.get("options", []))
        if not options and hasattr(page, "evaluate"):
            options = await page.evaluate(
                """() => Array.from(document.querySelectorAll("[role='listbox'] [role='option'], [role='option']")).map((opt) => ({
                    value: opt.getAttribute("data-value") || opt.getAttribute("value") || (opt.innerText || opt.textContent || "").trim(),
                    text: (opt.innerText || opt.textContent || "").trim(),
                }))"""
            ) or []
        matched = match_option(options, answer)
        if matched is None:
            return False
        option_locator = page.locator(f"[role='option']:has-text({matched['text']!r})").first
        if await option_locator.count() > 0:
            await option_locator.click()
            return True
        return False
    if control_type == "checkbox":
        normalized = answer.strip().lower()
        if normalized in _TRUTHY_ANSWERS:
            await page.locator(selector).check()
            return True
        if normalized in _FALSY_ANSWERS:
            await page.locator(selector).uncheck()
            return True
        return False
    return False


async def ensure_form_hydrated(
    page: Any,
    form_selectors: str,
    trigger_selectors: str | None = None,
    *,
    timeout_ms: int = 5000,
) -> None:
    """Wait for SPA-rendered ATS form or apply trigger, clicking trigger if needed."""
    form = page.locator(form_selectors).first
    if await form.count() > 0:
        return
    if trigger_selectors:
        combined = f"{form_selectors}, {trigger_selectors}"
        try:
            await page.locator(combined).first.wait_for(state="attached", timeout=timeout_ms)
        except Exception as exc:
            _log_wait_error("ensure_form_hydrated(combined)", exc)
        if await form.count() > 0:
            return
        apply_trigger = page.locator(trigger_selectors).first
        if await apply_trigger.count() > 0:
            await apply_trigger.click()
            await page.wait_for_load_state("domcontentloaded")
            try:
                await form.wait_for(state="attached", timeout=timeout_ms)
            except Exception as exc:
                _log_wait_error("ensure_form_hydrated(post-trigger)", exc)
            return
    try:
        await form.wait_for(state="attached", timeout=timeout_ms)
    except Exception as exc:
        _log_wait_error("ensure_form_hydrated(form)", exc)


async def find_submit_locator(page: Any, preferred_selectors: tuple[str, ...]) -> Any | None:
    """Locate a visible submit button on an ATS application form."""
    for selector in (*preferred_selectors, "button[type='submit']", "input[type='submit']"):
        locator = page.locator(selector).first
        if await locator.count() > 0 and await locator.is_visible():
            return locator
    role_button = page.get_by_role("button", name=re.compile(r"submit", re.IGNORECASE)).first
    if await role_button.count() > 0 and await role_button.is_visible():
        return role_button
    return None


async def submit_and_await_outcome(page: Any, submit_button: Any) -> None:
    """Click Submit and wait for confirmation, validation errors, or challenge widgets."""
    await submit_button.click()
    outcome_locator = page.locator(
        "#application_confirmation, #application-confirmation, .application-confirmation, "
        ".ashby-application-form-success, [data-testid='application-confirmation'], "
        "[data-qa='confirmation'], .confirmation, #security_code, "
        "input[name*='security_code'], input[name*='verification_code'], "
        ".application-error, .ashby-application-form-error, .ashby-application-form-field-error, "
        ".flash-error, [role='alert'], .field-error, "
        ".field_with_errors, .g-recaptcha, .h-captcha, .cf-turnstile"
    ).first
    try:
        await outcome_locator.wait_for(state="visible", timeout=5000)
    except Exception as exc:
        _log_wait_error("submit_and_await_outcome(wait_for)", exc)
        await page.wait_for_load_state("domcontentloaded")


async def run_ats_form_submission(
    request: SubmissionRequest,
    *,
    ats_label: str,
    discover_controls_js: str,
    preferred_submit_selectors: tuple[str, ...],
) -> ATSSubmissionResult:
    """Run shared ATS blocker detection, form filling, handoff, pause, and live submit."""
    page = request.page

    blocker: str | None = await page.evaluate(DETECT_BLOCKER_JS)
    if blocker is not None:
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.HANDOFF_REQUIRED,
            final_url=page.url,
            handoff_reason=blocker,
        )

    cover_letter_text = read_cover_letter_text(request)
    handled_selectors: set[str] = set()
    populated_selectors: set[str] = set()
    controls: list[dict[str, Any]] = []

    for _pass_idx in range(3):
        controls = await page.evaluate(discover_controls_js)
        populated_this_pass = False

        for control in controls:
            selector = control["selector"]
            if selector in handled_selectors:
                continue
            handled_selectors.add(selector)

            control_type = control["type"]
            label = control.get("label", "")
            populated = False

            if control_type == "file":
                upload_path = resolve_file_upload(request, control)
                if upload_path is not None:
                    await page.locator(selector).set_input_files(str(upload_path))
                    populated = True
            elif is_cover_letter_textarea(control):
                if cover_letter_text is not None:
                    await page.locator(selector).fill(cover_letter_text)
                    populated = True
            else:
                if control_type in {"text", "email", "tel", "url", "number", "textarea"}:
                    mapped_value = resolve_identity_text(request.profile.identity, control)
                    if mapped_value is not None and mapped_value != "":
                        await page.locator(selector).fill(mapped_value)
                        populated = True

                if not populated and label:
                    resolution = resolve_screening_question(request.profile, label)
                    if resolution.answered and resolution.answer is not None:
                        populated = await apply_screening_answer(page, control, resolution.answer)

            if populated:
                populated_selectors.add(selector)
                populated_this_pass = True

        if not populated_this_pass:
            break

    missing_fields: list[str] = []
    for control in controls:
        selector = control["selector"]
        if selector not in populated_selectors and control.get("required") and not control.get("hasValue"):
            label = control.get("label", "")
            field_label = label or control.get("name") or control.get("id") or "required_field"
            if field_label not in missing_fields:
                missing_fields.append(field_label)

    if missing_fields:
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.HANDOFF_REQUIRED,
            final_url=page.url,
            handoff_reason="unmapped_required_fields",
            missing_fields=tuple(missing_fields),
        )

    if request.mode == SubmissionMode.STOP_BEFORE_SUBMIT:
        request.pre_submit_screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=request.pre_submit_screenshot_path, full_page=True)
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
            final_url=page.url,
            pre_submit_screenshot_path=request.pre_submit_screenshot_path,
        )

    submit_button = await find_submit_locator(page, preferred_submit_selectors)
    if submit_button is None:
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.FAILED,
            final_url=page.url,
            error=f"Submit button not found on {ats_label} form",
        )

    await submit_and_await_outcome(page, submit_button)

    post_blocker: str | None = await page.evaluate(DETECT_BLOCKER_JS)
    if post_blocker is not None:
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.HANDOFF_REQUIRED,
            final_url=page.url,
            handoff_reason=post_blocker,
        )

    outcome: dict[str, str] = await page.evaluate(INSPECT_OUTCOME_JS)
    if outcome["kind"] == "confirmed":
        request.confirmation_screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=request.confirmation_screenshot_path, full_page=True)
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.SUBMITTED,
            final_url=page.url,
            confirmation_text=outcome["text"] or None,
            submitted_at=datetime.now(timezone.utc),
            confirmation_screenshot_path=request.confirmation_screenshot_path,
        )

    if outcome["kind"] == "error":
        return ATSSubmissionResult(
            status=ATSSubmissionStatus.FAILED,
            final_url=page.url,
            error=outcome["text"],
        )

    return ATSSubmissionResult(
        status=ATSSubmissionStatus.FAILED,
        final_url=page.url,
        error=f"Submission did not reach {ats_label} confirmation page",
    )
