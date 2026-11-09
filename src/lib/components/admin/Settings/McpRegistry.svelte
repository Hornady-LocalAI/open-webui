<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import AdminSettingField from './AdminSettingField.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import { getMcpRegistryConfig, setMcpRegistryConfig, syncMcpRegistry } from '$lib/apis/configs';

	const i18n = getContext<Writable<i18nType>>('i18n');

	// Called after a sync changes the saved connections, so the list above can reload.
	export let onSynced: () => void = () => {};

	const inputClass =
		'w-full h-7 rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-700 dark:focus:border-blue-500';
	const buttonClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2.5 text-xs font-normal transition disabled:opacity-60 disabled:cursor-not-allowed';

	type McpRegistryConfig = {
		ENABLE: boolean;
		URL: string;
		HEADER_NAME: string;
		HEADER_VALUE: string;
		HEADER_VALUE_SET?: boolean;
		REFRESH_INTERVAL: number;
		TIMEOUT: number;
		LAST_SYNC_AT?: number | null;
		LAST_SYNC_ERROR?: string | null;
		LAST_SYNC_COUNT?: number | null;
	};

	let config: McpRegistryConfig | null = null;
	let saving = false;
	let syncing = false;
	let lastResult: {
		added: string[];
		removed: string[];
		skipped: string[];
		duplicate_urls?: { id: string; url: string; existing: string }[];
	} | null = null;

	// The saved header value is never sent to the browser; an empty field keeps it.
	const payload = () => ({
		ENABLE: config?.ENABLE,
		URL: config?.URL ?? '',
		HEADER_NAME: config?.HEADER_NAME ?? '',
		HEADER_VALUE: config?.HEADER_VALUE || null,
		REFRESH_INTERVAL: Math.max(Number(config?.REFRESH_INTERVAL) || 0, 0),
		TIMEOUT: Number(config?.TIMEOUT) || 15
	});

	const load = (data: Omit<McpRegistryConfig, 'HEADER_VALUE'>) => {
		config = { ...data, HEADER_VALUE: '' };
	};

	const saveHandler = async () => {
		if (!config) return;
		saving = true;
		const res = await setMcpRegistryConfig(localStorage.token, payload()).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			load(res);
			toast.success($i18n.t('MCP registry settings saved'));
		}
		saving = false;
	};

	const syncHandler = async () => {
		if (!config) return;
		syncing = true;
		lastResult = null;
		const res = await syncMcpRegistry(localStorage.token, payload()).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) {
			load(res.config);
			lastResult = res;
			toast.success($i18n.t('Synced {{count}} MCP server(s)', { count: res.count }));
			onSynced();
		} else {
			// The settings were saved before the fetch; reload to show the recorded error.
			const latest = await getMcpRegistryConfig(localStorage.token).catch(() => null);
			if (latest) load(latest);
		}
		syncing = false;
	};

	const formatTime = (seconds?: number | null) =>
		seconds ? new Date(seconds * 1000).toLocaleString() : $i18n.t('Never');

	onMount(async () => {
		const res = await getMcpRegistryConfig(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (res) load(res);
	});
</script>

{#if config}
	<div class="flex flex-col gap-3">
		<AdminSettingRow
			label={$i18n.t('Sync MCP Servers from API')}
			description={$i18n.t(
				'Fetch a JSON list of MCP servers (key, name, url, auth) and keep them in the connections above. Each gets auth None, its key as the Access Variable, and a header with {{placeholder}} filled from the MCP Key Database, e.g. "X-Api-Key header" sends X-Api-Key: {{placeholder}}. Names become "Hy<name> MCP". Servers whose URL another connection already uses are skipped, and servers no longer listed are removed. Connections you add by hand are not changed.',
				{ placeholder: '{{MCP_KEY}}' }
			)}
			let:labelId
		>
			<Switch bind:state={config.ENABLE} ariaLabelledbyId={labelId} />
		</AdminSettingRow>

		{#if config.ENABLE}
			<AdminSettingField label={$i18n.t('API URL')} forId="mcp-registry-url">
				<input
					id="mcp-registry-url"
					class={inputClass}
					type="url"
					bind:value={config.URL}
					placeholder="https://registry.example.com/mcp-servers"
					autocomplete="off"
				/>
			</AdminSettingField>

			<div class="flex gap-2">
				<AdminSettingField
					className="w-40"
					label={$i18n.t('Auth Header')}
					description={$i18n.t('Blank sends no header')}
					forId="mcp-registry-header-name"
				>
					<input
						id="mcp-registry-header-name"
						class={inputClass}
						type="text"
						bind:value={config.HEADER_NAME}
						placeholder="X-Api-Key"
						autocomplete="off"
					/>
				</AdminSettingField>

				<AdminSettingField
					className="flex-1"
					label={$i18n.t('Key')}
					description={config.HEADER_VALUE_SET
						? $i18n.t('Saved. Leave blank to keep it.')
						: $i18n.t('Not set')}
				>
					<SensitiveInput
						variant="settings"
						bind:value={config.HEADER_VALUE}
						placeholder={config.HEADER_VALUE_SET ? '••••••••' : ''}
						required={false}
					/>
				</AdminSettingField>
			</div>

			<div class="flex gap-2">
				<AdminSettingField
					className="flex-1"
					label={$i18n.t('Refresh Interval (minutes)')}
					description={$i18n.t('0 turns automatic refresh off')}
					forId="mcp-registry-interval"
				>
					<input
						id="mcp-registry-interval"
						class={inputClass}
						type="number"
						min="0"
						bind:value={config.REFRESH_INTERVAL}
					/>
				</AdminSettingField>

				<AdminSettingField
					className="flex-1"
					label={$i18n.t('Timeout (seconds)')}
					forId="mcp-registry-timeout"
				>
					<input
						id="mcp-registry-timeout"
						class={inputClass}
						type="number"
						min="1"
						max="120"
						bind:value={config.TIMEOUT}
					/>
				</AdminSettingField>
			</div>

			<div class="text-[0.6875rem] text-gray-500">
				{$i18n.t('Last sync: {{time}}', { time: formatTime(config.LAST_SYNC_AT) })}
				{#if config.LAST_SYNC_ERROR}
					<span class="text-red-500">— {config.LAST_SYNC_ERROR}</span>
				{:else if config.LAST_SYNC_COUNT !== null && config.LAST_SYNC_COUNT !== undefined}
					— {$i18n.t('{{count}} server(s)', { count: config.LAST_SYNC_COUNT })}
				{/if}
				{#if lastResult}
					{#if lastResult.added.length}
						<div class="mt-0.5">
							{$i18n.t('Added:')}
							<span class="font-mono">{lastResult.added.join(', ')}</span>
						</div>
					{/if}
					{#if lastResult.removed.length}
						<div class="mt-0.5">
							{$i18n.t('Removed:')}
							<span class="font-mono">{lastResult.removed.join(', ')}</span>
						</div>
					{/if}
					{#if lastResult.skipped.length}
						<div class="mt-0.5">
							{$i18n.t('Skipped (missing key or url, or same ID as a hand-added connection):')}
							<span class="font-mono">{lastResult.skipped.join(', ')}</span>
						</div>
					{/if}
					{#if lastResult.duplicate_urls?.length}
						<div class="mt-0.5 text-amber-600 dark:text-amber-500">
							{$i18n.t('Skipped, URL already used by another connection:')}
							{#each lastResult.duplicate_urls as dup}
								<div class="font-mono">
									{dup.id} — {dup.url} ({$i18n.t('used by {{name}}', { name: dup.existing })})
								</div>
							{/each}
						</div>
					{/if}
				{/if}
			</div>
		{/if}

		<div class="flex justify-end gap-2">
			{#if config.ENABLE}
				<button
					class="{buttonClass} border border-gray-100 text-gray-700 hover:bg-gray-50 dark:border-gray-800 dark:text-gray-300 dark:hover:bg-gray-850"
					type="button"
					disabled={syncing || !config.URL}
					on:click={syncHandler}
				>
					{$i18n.t('Save & Sync Now')}
					{#if syncing}<Spinner className="size-3" />{/if}
				</button>
			{/if}
			<button
				class="{buttonClass} bg-gray-900 text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
				type="button"
				disabled={saving}
				on:click={saveHandler}
			>
				{$i18n.t('Save')}
				{#if saving}<Spinner className="size-3" />{/if}
			</button>
		</div>
	</div>
{:else}
	<div class="py-2">
		<Spinner />
	</div>
{/if}
