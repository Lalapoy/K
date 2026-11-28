# K: Gmail and WhatsApp

Everything is local and free. K reads aloud; she sends only after you say yes.

## Gmail (read-only inbox, sending with confirmation)
1. Turn on 2-Step Verification: <https://myaccount.google.com/security>
2. Make an app password called K: <https://myaccount.google.com/apppasswords>
3. In Terminal: `k mail setup`, then type your Gmail address and paste the
   app password (it is hidden and saved at `~/.openjarvis/connectors/gmail_imap.json`, mode 0600).

Say: "Hey K, any new emails?" / "Hey K, send an email to sam@example.com about
lunch saying see you at one" (K reads it back; say "yes" to send).
K only fetches headers with `BODY.PEEK` on a read-only mailbox, so nothing is
marked read. To email someone by name, K learns names from senders in your
inbox.

## WhatsApp (linked device, like WhatsApp Web)
1. Needs Node.js: `brew install node`.
2. `k whatsapp link --phone <number with country code, digits only>`
3. On your iPhone: WhatsApp > Settings > Linked Devices > Link a Device >
   "Link with phone number instead", then type the code shown in Terminal.
4. When Terminal says `status: connected`, press Ctrl-C and run
   `k whatsapp install` so the listener runs at login.

K keeps messages received **while the listener runs** in a local SQLite file
(`~/.openjarvis/k/whatsapp/inbox.db`); nothing leaves your Mac. She learns
contact names from people who message you; you can also say a full number.
Say: "Hey K, any WhatsApp messages?" / "Hey K, text Alex saying I'm running
late" (read back, then "yes"). "Remove the link" any time from WhatsApp >
Linked Devices, or `k whatsapp uninstall` and delete
`~/.openjarvis/k/whatsapp`.

## Self-reports
After an update K says what changed (from the git commit subjects) and what
broke after a crash, out loud on next start, and texts the same to your own
WhatsApp "message yourself" chat when linked. Turn off with `self_report = false` under `[k]`.
