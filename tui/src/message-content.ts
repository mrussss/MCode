export type MessageContentBlock =
  | { type: "text"; text: string }
  | { type: "image"; data: string; mime_type: "image/png" | "image/jpeg" | "image/webp" | "image/gif" };
export type MessageContent = string | MessageContentBlock[];
