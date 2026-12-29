"""Minimal page behind the link in the password-reset email.

Used when FRONTEND_BASE_URL points at this API (no separate web frontend). The token
is read by the script from the URL and never rendered into the HTML.
"""
from secrets import token_urlsafe

from fastapi.responses import HTMLResponse

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Reset password</title>
<style nonce="__NONCE__">
body{font-family:system-ui,sans-serif;background:#f4f5f7;color:#1c1e21;margin:0;padding:10vh 16px}
main{max-width:380px;margin:auto;background:#fff;border-radius:12px;padding:24px;box-shadow:0 1px 4px #0002}
h1{font-size:1.25rem;margin-top:0}
label{display:block;margin:14px 0 4px}
input,button{width:100%;box-sizing:border-box;font:inherit;padding:10px;border-radius:8px;border:1px solid #b8bcc4}
button{margin-top:18px;background:#1f5eff;color:#fff;border:0;cursor:pointer}
button:disabled{opacity:.6}
#message{min-height:1.4em;margin-bottom:0}
</style>
</head>
<body>
<main>
<h1>Choose a new password<br><span lang="ar" dir="rtl">اختر كلمة مرور جديدة</span></h1>
<form id="form">
<label for="password">New password / كلمة المرور الجديدة</label>
<input id="password" type="password" minlength="8" maxlength="128" autocomplete="new-password" required>
<label for="confirm">Repeat password / تأكيد كلمة المرور</label>
<input id="confirm" type="password" minlength="8" maxlength="128" autocomplete="new-password" required>
<button id="submit" type="submit">Save / حفظ</button>
</form>
<p id="message" role="status" dir="auto"></p>
</main>
<script nonce="__NONCE__">
const token = new URLSearchParams(location.search).get("token") || "";
history.replaceState(null, "", location.pathname);
const form = document.getElementById("form");
const message = document.getElementById("message");
const button = document.getElementById("submit");
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = document.getElementById("password").value;
  if (password !== document.getElementById("confirm").value) {
    message.textContent = "The passwords do not match. / كلمتا المرور غير متطابقتين.";
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch(location.pathname, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({token: token, new_password: password}),
    });
    if (response.ok) {
      form.remove();
      message.textContent = "Password changed. You can sign in now. / تم تغيير كلمة المرور، يمكنك تسجيل الدخول الآن.";
      return;
    }
    message.textContent = response.status === 429
      ? "Too many attempts. Try again later. / محاولات كثيرة، حاول لاحقًا."
      : "This link is invalid or has expired. Request a new one. / الرابط غير صالح أو منتهي، اطلب رابطًا جديدًا.";
  } catch (error) {
    message.textContent = "Connection failed. Try again. / فشل الاتصال، حاول مرة أخرى.";
  }
  button.disabled = false;
});
</script>
</body>
</html>
"""


def reset_password_page() -> HTMLResponse:
    nonce = token_urlsafe(16)
    return HTMLResponse(
        _PAGE.replace("__NONCE__", nonce),
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )
