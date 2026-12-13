// Paste this into https://script.google.com as a new project,
// replace WEBHOOK_SECRET with a random secret matching APPS_SCRIPT_SECRET in your .env,
// then Deploy -> New deployment -> Web app (Execute as: Me, Who has access: Anyone).

const WEBHOOK_SECRET = "change-this-to-your-apps-script-secret";

function doPost(e) {
  try {
    const payload = JSON.parse(e.postData.contents || "{}");
    if (!WEBHOOK_SECRET || payload.secret !== WEBHOOK_SECRET) {
      return ContentService
        .createTextOutput(JSON.stringify({ ok: false, error: "Unauthorized secret" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (!payload.to || !payload.subject) {
      return ContentService
        .createTextOutput(JSON.stringify({ ok: false, error: "Missing 'to' or 'subject'" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    MailApp.sendEmail({
      to: payload.to,
      subject: payload.subject,
      body: payload.textBody || "",
      htmlBody: payload.htmlBody || payload.textBody || ""
    });

    return ContentService
      .createTextOutput(JSON.stringify({ ok: true }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService
      .createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}
