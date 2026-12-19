/**
 * Upload size caps. They match the worker's (worker/app.py MAX_FILES,
 * MAX_FILE_BYTES, MAX_BODY_BYTES), so a file the web accepts is never refused
 * there for size. No imports: next.config.ts reads this file.
 */
export const MAX_FILES = 20;
export const MAX_FILE_MB = 20;
export const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
/** Every file at its cap, plus 1 MB for the other form fields and multipart overhead. */
export const MAX_REQUEST_BYTES = MAX_FILES * MAX_FILE_BYTES + 1024 * 1024;
