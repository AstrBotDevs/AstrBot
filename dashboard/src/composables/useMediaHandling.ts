import { ref, shallowRef, computed, watch } from 'vue';
import { fileApi } from '@/api/v1';
import { useChunkedUpload } from '@/composables/useChunkedUpload';

// Files at or above this size use resumable chunked upload instead of a
// single multipart POST.
const CHUNKED_UPLOAD_THRESHOLD = 32 * 1024 * 1024;

export interface StagedFileInfo {
    attachment_id: string;
    filename: string;
    original_name: string;
    url: string;  // blob URL for preview
    type: string;  // image, record, file, video
    signature?: string;
}

export interface FailedUploadView {
    name: string;
    size: number;
    error: string;
}

export interface ActiveUploadView {
    name: string;
    size: number;
    percent: number;
}

interface UploadEntry {
    file: File;
    signature: string;
    context: string;
    uploader: ReturnType<typeof useChunkedUpload>;
}

interface MediaHandlingOptions {
    contextKey?: () => string;
}

export function useMediaHandling(options: MediaHandlingOptions = {}) {
    const contextKey = () => options.contextKey?.() ?? '';
    const stagedFilesByContext = ref<Record<string, StagedFileInfo[]>>({});
    const stagedFiles = ref<StagedFileInfo[]>([]);
    let currentContext = contextKey();
    const currentContextRef = ref(currentContext);
    watch(contextKey, (nextContext) => {
        stagedFilesByContext.value[currentContext] = stagedFiles.value;
        currentContext = nextContext;
        currentContextRef.value = nextContext;
        stagedFiles.value = stagedFilesByContext.value[nextContext] ?? [];
    }, { flush: 'sync' });

    function stagedForContext(context: string): StagedFileInfo[] {
        if (context === currentContext) return stagedFiles.value;
        let files = stagedFilesByContext.value[context];
        if (!files) {
            files = [];
            stagedFilesByContext.value[context] = files;
        }
        return files;
    }

    function renameContext(oldContext: string, newContext: string) {
        if (oldContext === newContext) return;
        const pendingOld = pendingFileSignatures.get(oldContext);
        if (pendingOld && pendingOld.size > 0) {
            const target = pendingFor(newContext);
            pendingOld.forEach(signature => target.add(signature));
            pendingFileSignatures.delete(oldContext);
            contextAliases.set(oldContext, newContext);
            aliasPendingCounts.set(oldContext, pendingOld.size);
        } else {
            contextAliases.delete(oldContext);
            aliasPendingCounts.delete(oldContext);
        }

        const oldStaged = oldContext === currentContext
            ? stagedFiles.value
            : stagedFilesByContext.value[oldContext];
        if (oldStaged?.length) {
            if (newContext === currentContext) {
                stagedFiles.value = [...stagedFiles.value, ...oldStaged];
            } else {
                stagedForContext(newContext).push(...oldStaged);
            }
        }
        if (oldContext === currentContext) {
            stagedFiles.value = [];
        }
        delete stagedFilesByContext.value[oldContext];

        const oldActive = activeUploads.value[oldContext] ?? [];
        if (oldActive.length) {
            oldActive.forEach(entry => { entry.context = newContext; });
            setActive(newContext, [...activeFor(newContext), ...oldActive]);
            setActive(oldContext, []);
        }
        const oldFailed = failedUploads.value[oldContext] ?? [];
        if (oldFailed.length) {
            oldFailed.forEach(entry => { entry.context = newContext; });
            setFailed(newContext, [...failedFor(newContext), ...oldFailed]);
            setFailed(oldContext, []);
        }
    }
    const mediaCache = ref<Record<string, string>>({});
    const pendingFileSignatures = new Map<string, Set<string>>();
    // shallowRef: entries hold uploader instances whose internal refs must
    // stay intact (a deep ref() would unwrap them), so updates reassign.
    const failedUploads = shallowRef<Record<string, UploadEntry[]>>({});
    const activeUploads = shallowRef<Record<string, UploadEntry[]>>({});
    const contextAliases = new Map<string, string>();
    const aliasPendingCounts = new Map<string, number>();

    function resolveContext(context: string): string {
        let current = context;
        const seen = new Set<string>();
        while (contextAliases.has(current) && !seen.has(current)) {
            seen.add(current);
            current = contextAliases.get(current)!;
        }
        return current;
    }

    function pendingFor(context: string): Set<string> {
        let pending = pendingFileSignatures.get(context);
        if (!pending) {
            pending = new Set<string>();
            pendingFileSignatures.set(context, pending);
        }
        return pending;
    }

    function activeFor(context: string): UploadEntry[] {
        return activeUploads.value[context] ?? [];
    }

    function setActive(context: string, entries: UploadEntry[]) {
        activeUploads.value = { ...activeUploads.value, [context]: entries };
    }

    function failedFor(context: string): UploadEntry[] {
        return failedUploads.value[context] ?? [];
    }

    function setFailed(context: string, entries: UploadEntry[]) {
        failedUploads.value = { ...failedUploads.value, [context]: entries };
    }

    // Display-only projection of failed uploads for the input area.
    const failedUploadViews = computed<FailedUploadView[]>(() =>
        failedFor(currentContextRef.value).map(entry => ({
            name: entry.file.name,
            size: entry.file.size,
            error: entry.uploader.errorMessage.value
        }))
    );

    // Display-only projection of in-flight uploads (progress chips).
    const activeUploadViews = computed<ActiveUploadView[]>(() =>
        activeFor(currentContextRef.value).map(entry => ({
            name: entry.file.name,
            size: entry.file.size,
            percent: entry.uploader.percent.value
        }))
    );

    async function getFileSignature(file: File): Promise<string> {
        if (crypto?.subtle) {
            // Digest per block, then digest the concatenated block digests.
            // The signature is only used for in-session dedup and never
            // leaves the browser, so it does not need to be the canonical
            // SHA-256 of the whole file — only stable per file. This keeps
            // memory bounded at BLOCK bytes regardless of file size.
            const BLOCK = 8 * 1024 * 1024;
            const blockHashes: Uint8Array[] = [];
            for (let offset = 0; offset < file.size; offset += BLOCK) {
                const buf = await file.slice(offset, offset + BLOCK).arrayBuffer();
                blockHashes.push(new Uint8Array(await crypto.subtle.digest('SHA-256', buf)));
            }
            const combined = new Uint8Array(blockHashes.length * 32);
            blockHashes.forEach((h, i) => combined.set(h, i * 32));
            const digest = await crypto.subtle.digest('SHA-256', combined);
            const hash = Array.from(new Uint8Array(digest))
                .map(byte => byte.toString(16).padStart(2, '0'))
                .join('');
            return `sha256m:${hash}`;
        }

        return `meta:${file.name}:${file.size}:${file.type}:${file.lastModified}`;
    }

    function isDuplicateFile(signature: string, context: string) {
        const resolved = resolveContext(context);
        return (
            pendingFor(resolved).has(signature) ||
            stagedForContext(resolved).some(file => file.signature === signature) ||
            failedFor(resolved).some(entry => entry.signature === signature)
        );
    }

    async function getMediaFile(filename: string): Promise<string> {
        if (mediaCache.value[filename]) {
            return mediaCache.value[filename];
        }

        try {
            const response = await fileApi.getByName(filename);

            const blobUrl = URL.createObjectURL(response.data);
            mediaCache.value[filename] = blobUrl;
            return blobUrl;
        } catch (error) {
            console.error('Error fetching media file:', error);
            return '';
        }
    }

    function stageUploaded(file: File, data: any, signature: string, context: string): StagedFileInfo {
        const stagedFile = {
            attachment_id: data.attachment_id,
            filename: data.filename,
            original_name: file.name,
            url: URL.createObjectURL(file),
            type: data.type,
            signature
        };
        stagedForContext(context).push(stagedFile);
        return stagedFile;
    }

    async function uploadStagedFile(file: File): Promise<StagedFileInfo | undefined> {
        const context = contextKey();
        const signature = await getFileSignature(file);
        if (isDuplicateFile(signature, context)) return undefined;

        const targetContext = resolveContext(context);
        pendingFor(targetContext).add(signature);
        try {
            if (file.size >= CHUNKED_UPLOAD_THRESHOLD) {
                return await uploadChunkedStagedFile(file, signature, context);
            }
            const formData = new FormData();
            formData.append('file', file);
            const response = await fileApi.upload(formData);
            return stageUploaded(file, response.data.data, signature, resolveContext(context));
        } catch (err) {
            console.error('Error uploading file:', err);
            return undefined;
        } finally {
            const resolved = resolveContext(context);
            const pending = pendingFor(resolved);
            pending.delete(signature);
            if (pending.size === 0) pendingFileSignatures.delete(resolved);
            if (contextAliases.has(context)) {
                const remaining = (aliasPendingCounts.get(context) ?? 1) - 1;
                if (remaining <= 0) {
                    contextAliases.delete(context);
                    aliasPendingCounts.delete(context);
                } else {
                    aliasPendingCounts.set(context, remaining);
                }
            }
        }
    }

    // Large files go through the resumable chunked upload endpoints; a
    // failure keeps the session entry so the user can resume from the
    // last received chunk instead of starting over.
    async function uploadChunkedStagedFile(file: File, signature: string, context: string): Promise<StagedFileInfo | undefined> {
        const uploader = useChunkedUpload({
            initUpload: ({ filename, total_size }) =>
                fileApi.initUpload({ filename, total_size, content_type: file.type }),
            uploadChunk: fileApi.uploadChunk,
            completeUpload: fileApi.completeUpload,
            abortUpload: fileApi.abortUpload,
            statusUpload: fileApi.statusUpload
        });
        const entryContext = resolveContext(context);
        const entry: UploadEntry = { file, signature, context: entryContext, uploader };
        setActive(entryContext, [...activeFor(entryContext), entry]);
        const result = await uploader.start(file);
        const completedContext = resolveContext(context);
        setActive(completedContext, activeFor(completedContext).filter(e => e !== entry));
        if (result) {
            return stageUploaded(file, result, signature, completedContext);
        }
        if (uploader.status.value === 'error') {
            setFailed(completedContext, [...failedFor(completedContext), entry]);
        }
        return undefined;
    }

    function cancelActiveUpload(index: number) {
        const entry = activeFor(currentContextRef.value)[index];
        if (!entry) return;
        // The start() promise settles as cancelled; the entry is removed by
        // the settle path in uploadChunkedStagedFile.
        void entry.uploader.cancel();
    }

    async function retryFailedUpload(index: number): Promise<StagedFileInfo | undefined> {
        const context = currentContextRef.value;
        const entry = failedFor(context)[index];
        if (!entry) return undefined;
        // Move to active: blocks a second click from running resume()
        // concurrently on the same session and shows live progress.
        setFailed(context, failedFor(context).filter(e => e !== entry));
        setActive(context, [...activeFor(context), entry]);
        const result = await entry.uploader.resume();
        setActive(context, activeFor(context).filter(e => e !== entry));
        if (!result) {
            if (entry.uploader.status.value === 'error') {
                setFailed(context, [...failedFor(context), entry]);
            }
            return undefined;
        }
        return stageUploaded(entry.file, result, entry.signature, entry.context);
    }

    async function discardFailedUpload(index: number) {
        const context = currentContextRef.value;
        const entry = failedFor(context)[index];
        if (!entry) return;
        setFailed(context, failedFor(context).filter(e => e !== entry));
        await entry.uploader.cancel();
    }

    async function processAndUploadImage(file: File) {
        return uploadStagedFile(file);
    }

    async function processAndUploadFile(file: File) {
        return uploadStagedFile(file);
    }

    async function handlePaste(event: ClipboardEvent) {
        const items = event.clipboardData?.items;
        if (!items) return;

        for (let i = 0; i < items.length; i++) {
            if (items[i].type.indexOf('image') !== -1) {
                const file = items[i].getAsFile();
                if (file) {
                    await processAndUploadImage(file);
                }
            }
        }
    }

    function removeImage(index: number) {
        // 找到第 index 个图片类型的文件
        let imageCount = 0;
        for (let i = 0; i < stagedFiles.value.length; i++) {
            if (stagedFiles.value[i].type === 'image') {
                if (imageCount === index) {
                    const fileToRemove = stagedFiles.value[i];
                    if (fileToRemove.url.startsWith('blob:')) {
                        URL.revokeObjectURL(fileToRemove.url);
                    }
                    stagedFiles.value.splice(i, 1);
                    return;
                }
                imageCount++;
            }
        }
    }

    function removeAudio() {
        for (let i = stagedFiles.value.length - 1; i >= 0; i--) {
            if (stagedFiles.value[i].type !== 'record') continue;

            const fileToRemove = stagedFiles.value[i];
            if (fileToRemove.url.startsWith('blob:')) {
                URL.revokeObjectURL(fileToRemove.url);
            }
            stagedFiles.value.splice(i, 1);
        }
    }

    function removeFile(index: number) {
        // Find the requested non-image, non-audio attachment.
        let fileCount = 0;
        for (let i = 0; i < stagedFiles.value.length; i++) {
            if (
                stagedFiles.value[i].type !== 'image' &&
                stagedFiles.value[i].type !== 'record'
            ) {
                if (fileCount === index) {
                    const fileToRemove = stagedFiles.value[i];
                    if (fileToRemove.url.startsWith('blob:')) {
                        URL.revokeObjectURL(fileToRemove.url);
                    }
                    stagedFiles.value.splice(i, 1);
                    return;
                }
                fileCount++;
            }
        }
    }

    function clearStaged(options: { revokeUrls?: boolean } = {}) {
        const { revokeUrls = true } = options;
        if (revokeUrls) {
            // 清理文件的 blob URLs
            stagedFiles.value.forEach(file => {
                if (file.url.startsWith('blob:')) {
                    URL.revokeObjectURL(file.url);
                }
            });
        }
        stagedFiles.value = [];
    }

    function revokeStagedFiles(files: StagedFileInfo[]) {
        files.forEach(file => {
            if (file.url.startsWith('blob:')) {
                URL.revokeObjectURL(file.url);
            }
        });
    }

    function discardStaged(context: string) {
        if (context === currentContext) {
            revokeStagedFiles(stagedFiles.value);
            stagedFiles.value = [];
        } else if (stagedFilesByContext.value[context]) {
            revokeStagedFiles(stagedFilesByContext.value[context]);
        }
        delete stagedFilesByContext.value[context];
    }

    function cleanupMediaCache() {
        revokeStagedFiles(stagedFiles.value);
        Object.values(stagedFilesByContext.value).forEach(revokeStagedFiles);
        stagedFiles.value = [];
        stagedFilesByContext.value = {};
        Object.values(mediaCache.value).forEach(url => {
            if (url.startsWith('blob:')) {
                URL.revokeObjectURL(url);
            }
        });
        mediaCache.value = {};
    }

    // 计算属性：获取图片的 URL 列表（用于预览）
    const stagedImagesUrl = computed(() => 
        stagedFiles.value.filter(f => f.type === 'image').map(f => f.url)
    );

    const stagedAudioUrl = computed(() =>
        stagedFiles.value.find(f => f.type === 'record')?.url || ''
    );

    // 计算属性：获取非图片文件列表
    const stagedNonImageFiles = computed(() => 
        stagedFiles.value.filter(f => f.type !== 'image' && f.type !== 'record')
    );

    return {
        stagedImagesUrl,
        stagedAudioUrl,
        stagedFiles,
        stagedNonImageFiles,
        failedUploadViews,
        activeUploadViews,
        getMediaFile,
        processAndUploadImage,
        processAndUploadFile,
        handlePaste,
        removeImage,
        removeAudio,
        removeFile,
        retryFailedUpload,
        discardFailedUpload,
        cancelActiveUpload,
        clearStaged,
        discardStaged,
        renameContext,
        cleanupMediaCache
    };
}
