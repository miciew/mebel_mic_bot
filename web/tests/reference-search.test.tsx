import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, it, expect } from "vitest";
import { Providers } from "@/app/providers";
import { SearchForm } from "@/features/search/SearchForm";
import { usePhotoState } from "@/features/search/SearchProvider";
import { router } from "./setup";
function PhotoSubmissionProbe() {
  const { submission } = usePhotoState();
  return (
    <output data-testid="submission">
      {submission
        ? JSON.stringify({ name: submission.image.name, q: submission.q })
        : ""}
    </output>
  );
}
describe("Reference search presentations", () => {
  it("sends a complete ID request from the header through the same route", async () => {
    render(
      <Providers>
        <SearchForm variant="nav" label="Поиск в шапке сайта" />
      </Providers>,
    );
    await userEvent.type(screen.getByRole("searchbox"), "MIC00069, MIC00070");
    await userEvent.click(
      screen.getByRole("button", { name: "Найти в каталоге" }),
    );
    const url = new URL(router.push.mock.calls[0][0], "http://localhost");
    expect(url.pathname).toBe("/catalog");
    expect(url.searchParams.get("q")).toBe("MIC00069, MIC00070");
  });
  it("preserves the selected photo and full caption in the compact presentation", async () => {
    render(
      <Providers>
        <SearchForm variant="inline" />
        <PhotoSubmissionProbe />
      </Providers>,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Найти по фото" }),
    );
    const file = new File(["photo"], "kitchen.jpg", { type: "image/jpeg" });
    await userEvent.upload(
      screen.getByLabelText("Выбрать фотографию мебели"),
      file,
    );
    await userEvent.type(
      screen.getByRole("searchbox"),
      "белая кухня до 150000",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Найти похожее" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("submission")).toHaveTextContent("kitchen.jpg"),
    );
    expect(JSON.parse(screen.getByTestId("submission").textContent!)).toEqual({
      name: "kitchen.jpg",
      q: "белая кухня до 150000",
    });
    expect(router.push).toHaveBeenCalledWith("/catalog?mode=photo");
  });
});
