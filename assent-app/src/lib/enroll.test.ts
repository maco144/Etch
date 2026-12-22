import { describe, expect, it } from "vitest";
import { approverCode, enrollmentStatement, parseApproverHint, parseEnrollment } from "./enroll";
import expected from "./__fixtures__/approver-code.json";
import events from "./__fixtures__/passkey-events.json";

describe("enroll", () => {
  it("shows the same code Python computes", async () => {
    expect(await approverCode(expected.enrollment_id, events[0].signer.passkey.public_key)).toBe(expected.code);
  });

  it("signs exactly the fields Python checks", () => {
    const invite = { type: "etch-assent-approver-invite/1", organization: "Acme", name: "Zoë", email: "z@x.co" } as const;
    expect(JSON.parse(enrollmentStatement("abc", invite))).toEqual({
      type: "etch-assent-approver/1", enrollment_id: "abc", organization: "Acme", name: "Zoë", email: "z@x.co",
    });
  });

  it("refuses a link that holds something other than an invite", () => {
    expect(() => parseEnrollment(new TextEncoder().encode('{"type":"x"}'))).toThrow("isn't an approver invite");
  });

  it("reads the approver from a sign link, and nothing from an ordinary one", () => {
    // Python: b64url(json.dumps({"name": "Zoë", "email": "z@x.co", "credential_id": "Yw==", "public_key": "cA=="}))
    const hint = "eyJuYW1lIjoiWm9cdTAwZWIiLCJlbWFpbCI6InpAeC5jbyIsImNyZWRlbnRpYWxfaWQiOiJZdz09IiwicHVibGljX2tleSI6ImNBPT0ifQ";
    expect(parseApproverHint(`#key=k&wt=t&approver=${hint}`)).toEqual({
      name: "Zoë", email: "z@x.co", passkey: { credentialId: "Yw==", publicKey: "cA==" },
    });
    expect(parseApproverHint("#key=k&wt=t")).toBeNull();
  });
});
