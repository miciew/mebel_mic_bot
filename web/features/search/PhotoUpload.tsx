"use client";
import { useEffect, useRef, useState } from "react";
import Image from "next/image";
import { MAX_PHOTO_BYTES } from "@/lib/api/photo-search";
import { usePhotoState } from "./SearchProvider";
import { Icon } from "@/components/ui/Icon";

export function PhotoUpload() {
  const { photo, setPhoto } = usePhotoState();
  const input = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState("");
  const [error, setError] = useState("");
  const [dragging, setDragging] = useState(false);
  useEffect(() => {
    if (!photo) return;
    const url = URL.createObjectURL(photo);
    let active = true;
    // Publish the browser-owned resource after creation; never allocate object URLs in render.
    queueMicrotask(() => {
      if (active) setPreview(url);
    });
    return () => {
      active = false;
      URL.revokeObjectURL(url);
    };
  }, [photo]);
  function choose(file?: File) {
    if (!file) return;
    if (!file.size || file.size > MAX_PHOTO_BYTES) {
      setError("Выберите фотографию размером до 10 МБ.");
      return;
    }
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      setError("Поддерживаются JPEG, PNG и WEBP.");
      return;
    }
    setError("");
    setPhoto(file);
  }
  return (
    <div className="photo-upload">
      <input
        ref={input}
        className="sr-only"
        type="file"
        accept="image/jpeg,image/png,image/webp"
        aria-label="Выбрать фотографию мебели"
        onChange={(event) => {
          choose(event.target.files?.[0]);
          event.target.value = "";
        }}
      />
      <div
        className={`photo-dropzone ${dragging ? "is-dragging" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          choose(event.dataTransfer.files[0]);
        }}
      >
        {photo && preview ? (
          <div className="photo-preview">
            <Image
              src={preview}
              alt="Выбранная фотография мебели"
              width={180}
              height={140}
              unoptimized
            />
            <div>
              <strong>Фотография выбрана</strong>
              <p>{photo.name}</p>
              <button
                className="text-button"
                type="button"
                onClick={() => setPhoto(null)}
              >
                Удалить фото
              </button>
            </div>
          </div>
        ) : (
          <>
            <span className="camera-symbol" aria-hidden="true">
              <Icon name="camera" />
            </span>
            <p>
              Перетащите фотографию сюда
              <br />
              <span>или выберите её на устройстве</span>
            </p>
          </>
        )}
        <button
          className="button button-secondary"
          type="button"
          onClick={() => input.current?.click()}
        >
          {photo ? "Заменить фото" : "Выбрать фотографию"}
        </button>
      </div>
      <p className="field-hint">
        Одно фото JPEG, PNG или WEBP до 10 МБ. Лучше, если нужный предмет виден
        целиком.
      </p>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
