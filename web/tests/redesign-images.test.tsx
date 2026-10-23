import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ProductImage } from "@/components/products/ProductImage";
import { ProductGallery } from "@/components/products/ProductGallery";

describe("Product photographs", () => {
  it.each(["jpg", "png", "webp"])(
    "attempts the real %s URL before displaying a fallback",
    async (extension) => {
      const url = `https://example.test/furniture.${extension}`;
      const { container } = render(<ProductImage src={url} name="Мебель" />);
      const img = screen.getByRole("img");
      expect(img).toHaveAttribute("src", url);
      expect(container.querySelector(".image-skeleton")).toBeInTheDocument();
      fireEvent.load(img);
      await waitFor(() =>
        expect(
          container.querySelector(".image-skeleton"),
        ).not.toBeInTheDocument(),
      );
      expect(img).toHaveAttribute("src", url);
    },
  );
  it("preserves a direct Dropbox URL and falls back only on an actual error", () => {
    const url =
      "https://www.dropbox.com/scl/fi/test/photo.jpg?rlkey=public&raw=1";
    render(<ProductImage src={url} name="Товар" />);
    expect(screen.getByRole("img")).toHaveAttribute("src", url);
    fireEvent.error(screen.getByRole("img"));
    expect(screen.getByRole("img").getAttribute("src")).toMatch(
      /\/product-placeholder\.svg$/,
    );
  });
  it("does not carry an old error to a new source", () => {
    const { rerender } = render(
      <ProductImage src="https://example.test/old.jpg" name="Мебель" />,
    );
    fireEvent.error(screen.getByRole("img"));
    rerender(<ProductImage src="https://example.test/new.jpg" name="Мебель" />);
    expect(screen.getByRole("img")).toHaveAttribute(
      "src",
      "https://example.test/new.jpg",
    );
  });
  it("shows a neutral fallback when there is no photograph", () => {
    const { container } = render(<ProductImage name="Мебель" />);
    expect(
      new URL(screen.getByRole("img").getAttribute("src")!, "http://localhost")
        .pathname,
    ).toBe("/product-placeholder.svg");
    expect(container.querySelector(".image-skeleton")).not.toBeInTheDocument();
  });
  it("switches real gallery media and leaves video support intact", () => {
    const { container } = render(
      <ProductGallery
        photos={[
          "https://example.test/one.jpg",
          "https://example.test/two.webp",
          "https://example.test/clip.mp4",
        ]}
        name="Анна"
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Медиа 2" }));
    expect(container.querySelector(".gallery-main img")).toHaveAttribute(
      "src",
      "https://example.test/two.webp",
    );
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "https://example.test/two.webp",
    );
    fireEvent.click(screen.getByRole("button", { name: "Медиа 3" }));
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "https://example.test/clip.mp4",
    );
  });
});
