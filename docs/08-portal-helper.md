# 08 — Portal Helper (later phase)

Goal: remove most manual typing on government portals (Sarathi for licences, Vahan for RC services) while the owner stays in control of every legally and security-sensitive step.

## What it does
1. In the office app, the owner opens a request and clicks **Fill on portal** → the app creates a short-lived fill token (10 min) for that request.
2. The owner's Chrome (where he is logged in to the portal himself) runs the **Vennela Portal Helper** extension (Manifest V3). On a supported portal page, the extension shows a side panel: "Fill for Lakshmi Devi · Learner licence".
3. The extension fetches the request's data with the token from `GET /api/helper/requests/{token}` and fills fields: names, date of birth, address, RTO office, vehicle class, vehicle number, etc. It selects dropdowns and radio buttons.
4. It attaches documents from the vault (downloads them through the API into the file inputs) where the page allows.
5. On the slot page it navigates the calendar to the customer's preferred dates **once**; the owner picks the slot.
6. It highlights the **OTP field, CAPTCHA, fee payment and the final Submit button** for the owner and does nothing there.
7. After submission it reads the confirmation page (application number, slot date/time/place) and, after the owner confirms in the side panel, posts them to `POST /api/helper/requests/{token}/result` → request updated (stage, slot), WhatsApp confirmation sent.

## Hard limits (enforced in code and code review)
- Never solves, reads or transmits CAPTCHA images; never reads or types OTPs; never enters payment details; never clicks the final Submit or Pay.
- No background polling or repeated slot checking. One action per owner click.
- Runs only on the owner's logged-in session; stores no portal credentials.
- Only on allow-listed portal hosts (configurable). Data minimised: only the fields needed for that form.
- Every fill logs an activity row (who, request, portal page, fields filled — not values for ID numbers).

## Building it
- Field mapping per flow in `helper/flows/*.json` (selector → request field), so portal layout changes need only a mapping update, not new code.
- First flows (confirm with owner which are most frequent): LL application, DL test slot, RC transfer (Forms 29/30), duplicate RC.
- Get a screen recording of the owner doing each flow once (customer ID numbers and OTP blurred) to build the mappings.
- Before the extension, the owner can try **Claude in Chrome** to fill a form while he watches, with the same limits, to learn each flow.
- Test on real jobs only with the owner present; never with fake submissions to the portal.

## Risk notes
- Portal pages change without notice → mapping must fail loudly ("field not found, fill manually") rather than fill the wrong field.
- Check the portals' terms of use before release; this is an assistive autofill on the owner's own session, not an unattended bot.
