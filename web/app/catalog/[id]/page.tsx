import { cache } from "react";
import Link from "next/link";
import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { getProduct } from "@/lib/api/products";
import { ApiRequestError } from "@/lib/api/client";
import { siteConfig } from "@/lib/site-config";
import { ProductGallery } from "@/components/products/ProductGallery";
import { ProductDetails } from "@/components/products/ProductDetails";
import { productHref } from "@/lib/format";

export const dynamic = "force-dynamic";
const loadProduct = cache(getProduct);
export async function generateMetadata({
  params,
}: {
  params: Promise<{ id: string }>;
}): Promise<Metadata> {
  const { id } = await params;
  const product = await loadProduct(id).catch(() => null);
  const { origin } = siteConfig();
  return {
    title: product?.name || "Товар",
    description: product
      ? `${product.name}. ${product.category}. ${product.size}`
      : undefined,
    alternates: origin
      ? { canonical: `${origin}${productHref(id)}` }
      : undefined,
  };
}
export default async function ProductPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const product = await loadProduct(id).catch((error) => {
    if (error instanceof ApiRequestError && error.status === 404) notFound();
    if (
      error instanceof ApiRequestError &&
      error.code === "PRODUCT_ID_AMBIGUOUS"
    )
      throw new Error("Артикул требует уточнения у менеджера.");
    throw new Error("Не удалось загрузить товар. Попробуйте позже.");
  });
  return (
    <div className="container page-content">
      <nav className="breadcrumbs" aria-label="Хлебные крошки">
        <Link href="/">Главная</Link>
        <span>/</span>
        <Link href="/catalog">Каталог</Link>
        <span>/</span>
        <span>{product.name || product.id}</span>
      </nav>
      <div className="product-page">
        <ProductGallery photos={product.photos} name={product.name} />
        <ProductDetails
          product={product}
          managerUrl={siteConfig().managerUrl}
        />
      </div>
    </div>
  );
}
