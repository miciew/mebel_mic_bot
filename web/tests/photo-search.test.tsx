import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Providers } from "@/app/providers";
import { SearchResults } from "@/features/search/SearchResults";
import { product, search, json } from "./fixtures";

const image = () =>
  new File(["fixture-image"], "kitchen.jpg", { type: "image/jpeg" });
async function upload() {
  await userEvent.upload(
    screen.getByLabelText("Выбрать фотографию мебели"),
    image(),
  );
  expect(
    await screen.findByRole("img", { name: "Выбранная фотография мебели" }),
  ).toBeInTheDocument();
}
describe("Photo search", () => {
  it("previews a photo and sends it together with the full caption", async () => {
    const fetch = vi.fn().mockResolvedValue(json(search([product()])));
    vi.stubGlobal("fetch", fetch);
    render(
      <Providers>
        <SearchResults q="" photoMode />
      </Providers>,
    );
    await upload();
    expect(fetch).not.toHaveBeenCalled();
    await userEvent.type(
      screen.getByRole("searchbox"),
      "белая кухня до 150000",
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Найти похожее/ }),
    );
    expect(
      await screen.findByRole("link", { name: "Анна" }),
    ).toBeInTheDocument();
    const request = fetch.mock.calls[0][1] as RequestInit;
    expect(request.method).toBe("POST");
    expect((request.body as FormData).get("q")).toBe("белая кухня до 150000");
    expect((request.body as FormData).get("image")).toBeInstanceOf(File);
    expect(
      (request.headers as Record<string, string>)["Content-Type"],
    ).toBeUndefined();
  });
  it("keeps the selected photo and displays a safe API error", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          json({ error: { code: "PHOTO_SEARCH_BUSY", message: "busy" } }, 429),
        ),
    );
    render(
      <Providers>
        <SearchResults q="" photoMode />
      </Providers>,
    );
    await upload();
    await userEvent.click(
      screen.getByRole("button", { name: /Найти похожее/ }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Сейчас много запросов",
    );
    expect(
      screen.getByRole("img", { name: "Выбранная фотография мебели" }),
    ).toBeInTheDocument();
  });
  it("reuses the same file when answering a clarification", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        json(
          search([], {
            needs_clarification: true,
            clarification: {
              type: "model_or_category",
              field: null,
              message: "Выберите смысл",
              options: ["model"],
              data: {},
            },
          }),
        ),
      )
      .mockResolvedValueOnce(json(search([product()])));
    vi.stubGlobal("fetch", fetch);
    render(
      <Providers>
        <SearchResults q="" photoMode />
      </Providers>,
    );
    await upload();
    await userEvent.type(screen.getByRole("searchbox"), "кухня");
    await userEvent.click(
      screen.getByRole("button", { name: /Найти похожее/ }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Искать модель" }),
    );
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    const first = (fetch.mock.calls[0][1] as RequestInit).body as FormData;
    const second = (fetch.mock.calls[1][1] as RequestInit).body as FormData;
    expect(second.get("image")).toBe(first.get("image"));
    expect(second.get("interpretation")).toBe("model");
  });
  it("rejects unsupported files and releases preview URLs", async () => {
    const { unmount } = render(
      <Providers>
        <SearchResults q="" photoMode />
      </Providers>,
    );
    await userEvent
      .setup({ applyAccept: false })
      .upload(
        screen.getByLabelText("Выбрать фотографию мебели"),
        new File(["text"], "file.txt", { type: "text/plain" }),
      );
    expect(screen.getByRole("alert")).toHaveTextContent("Поддерживаются JPEG");
    await upload();
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:photo-fixture");
  });
});
