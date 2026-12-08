import { ApiError, getJson } from "./client";

const META = {
  api_version: "v1",
  read_only: true,
  generated_at: "2026-12-08T06:00:00Z",
  database: "AVAILABLE",
  environment: "SIMULATION",
};

function answer(body: unknown, status = 200): typeof fetch {
  return vi.fn(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
  );
}

describe("read API client", () => {
  it("asks for no cache and no credentials, on the versioned same-origin path", async () => {
    const fetcher = answer({ meta: META });
    await getJson("services", fetcher);
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/services",
      expect.objectContaining({ method: "GET", cache: "no-store", credentials: "omit" }),
    );
  });

  it("reports an unreachable API as such, without inventing data", async () => {
    const fetcher: typeof fetch = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(getJson("services", fetcher)).rejects.toMatchObject({ failure: "unreachable" });
  });

  it("reads a relay error without an API error code as an unreachable API", async () => {
    const fetcher: typeof fetch = vi.fn(async () => new Response("", { status: 500 }));
    await expect(getJson("services", fetcher)).rejects.toMatchObject({ failure: "unreachable", status: 500 });
  });

  it("reports an HTTP refusal with its status only", async () => {
    await expect(getJson("services", answer({ error: "forbidden_origin" }, 403))).rejects.toMatchObject({
      failure: "http",
      status: 403,
    });
  });

  it.each([
    ["not read-only", { meta: { ...META, read_only: false } }],
    ["unknown version", { meta: { ...META, api_version: "v2" } }],
    ["no envelope", { services: [] }],
    ["a real-account origin", { meta: META, services: [{ source: { name: "x", data_origin: "XM_REAL" } }] }],
    ["a real expected origin", { meta: META, environment: { expected_data_origin: "XM_REAL" } }],
  ])("refuses a response with %s", async (_name, body) => {
    const failure = getJson("services", answer(body));
    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toMatchObject({ failure: "refused" });
  });

  it("refuses a body that is not JSON", async () => {
    const fetcher: typeof fetch = vi.fn(async () => new Response("<html>", { status: 200 }));
    await expect(getJson("services", fetcher)).rejects.toMatchObject({ failure: "refused" });
  });
});
