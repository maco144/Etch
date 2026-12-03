import { describe, expect, it } from "vitest";
import { unzipSync } from "fflate";
import { chooseSendMethod, scanFilename, zipOriginals } from "./send";

const file = { name: "x.pdf" } as File;

describe("chooseSendMethod", () => {
  it("downloads when there is no navigator", () => {
    expect(chooseSendMethod(undefined, file)).toBe("download");
  });
  it("downloads when the browser has no canShare", () => {
    expect(chooseSendMethod({} as Pick<Navigator, "canShare">, file)).toBe("download");
  });
  it("downloads when files can't be shared", () => {
    expect(chooseSendMethod({ canShare: () => false }, file)).toBe("download");
  });
  it("shares when files can be shared", () => {
    expect(chooseSendMethod({ canShare: () => true }, file)).toBe("share");
  });
});

describe("zipOriginals", () => {
  it("packs every photo under its name", () => {
    const z = zipOriginals([
      { name: "page-1.jpg", bytes: new Uint8Array([1, 2, 3]) },
      { name: "page-2.jpg", bytes: new Uint8Array([4]) },
    ]);
    expect(String.fromCharCode(z[0], z[1])).toBe("PK");
    const files = unzipSync(z);
    expect(Object.keys(files).sort()).toEqual(["page-1.jpg", "page-2.jpg"]);
    expect(Array.from(files["page-1.jpg"])).toEqual([1, 2, 3]);
  });
});

describe("scanFilename", () => {
  it("names the PDF by local date", () => {
    expect(scanFilename(new Date(2026, 11, 3, 9, 5))).toBe("Scanned form - 2026-12-03.pdf");
  });
});
