import { Workspace, type WorkspaceSlots } from "./Workspace"
import { ConversationThreadView, LeftConversationsDrawer, NotesPanel } from "./journal"
import { SourceReader, SourcesPanel } from "./sources"
import { TabZoomBoundary } from "./tabs/TabZoomBoundary"
import { WorkspaceTabDragLayer } from "./tabs/WorkspaceTabDragLayer"

const slots: WorkspaceSlots = {
  renderSources: ({
    notebookId,
    selectedSourceId,
    refreshVersion,
    onSelectSource,
    onPinSource,
    confirmSourceDeletion,
    onSourceDeleted,
    onOpenNote,onNotes,organizing,
    onOpenObsidianMount,
  }) => (
    <SourcesPanel
      notebookId={notebookId}
      selectedId={selectedSourceId}
      refreshVersion={refreshVersion}
      onSelect={onSelectSource}
      onDoubleClick={onPinSource}
      confirmSourceDeletion={confirmSourceDeletion}
      onSourceDeleted={onSourceDeleted}
      onOpenNote={onOpenNote} onNotes={onNotes} organizing={organizing}
      onOpenObsidianMount={onOpenObsidianMount}
    />
  ),
  renderReader: ({
    notebookId,
    sourceId,
    citationNavigation,
    onDirtyChange,
    onCitationUnavailable,
  }) => (
    <SourceReader
      notebookId={notebookId}
      sourceId={sourceId}
      citationNavigation={citationNavigation}
      onDirtyChange={onDirtyChange}
      onCitationUnavailable={onCitationUnavailable}
    />
  ),
  renderNotes: ({ notebookId, selectedNoteId, onNoteSaved, onDirtyChange, onOpenSource,...layout }) => (
    <NotesPanel {...layout}
      notebookId={notebookId}
      hideRailTitle
      selectedNoteId={selectedNoteId}
      onNoteSaved={onNoteSaved}
      onDirtyChange={onDirtyChange}
      onOpenSource={onOpenSource}
    />
  ),
  renderConversationsDrawer: ({
    notebookId,
    refreshVersion,
    openConversationIds,
    activeConversationId,
    streamingConversationIds,
    onOpenConversation,
    onOpenRegularConversation,
    onSplitOpenConversation,
    onConversationsLoaded,
    onConversationRenamed,
    onConversationDeleted,
    onConversationMetaChanged,
  }) => (
    <LeftConversationsDrawer
      notebookId={notebookId}
      refreshVersion={refreshVersion}
      openConversationIds={openConversationIds}
      activeConversationId={activeConversationId}
      streamingConversationIds={streamingConversationIds}
      onOpenConversation={onOpenConversation}
      onOpenRegularConversation={onOpenRegularConversation}
      onSplitOpenConversation={onSplitOpenConversation}
      onConversationsLoaded={onConversationsLoaded}
      onConversationRenamed={onConversationRenamed}
      onConversationDeleted={onConversationDeleted}
      onConversationMetaChanged={onConversationMetaChanged}
    />
  ),
  renderConversationThread: ({
    navigation,
    notebookId,
    conversationId,
    conversationTitle,
    updatedAt,
    onOpenHub,
    onConversationRenamed,
    onOpenCitation,
    onConversationUpdated,
    onActiveTurnPromoted,
    onBranchFromMessage,
    onConversationStreamingChange,
    unavailableCitationKeys,
  }) => (
    <ConversationThreadView
      navigation={navigation}
      key={conversationId}
      notebookId={notebookId}
      conversationId={conversationId}
      conversationTitle={conversationTitle}
      updatedAt={updatedAt}
      onOpenHub={onOpenHub}
      onConversationRenamed={onConversationRenamed}
      onOpenCitation={onOpenCitation}
      onConversationUpdated={onConversationUpdated}
      onActiveTurnPromoted={onActiveTurnPromoted}
      onBranchFromMessage={onBranchFromMessage}
      onConversationStreamingChange={onConversationStreamingChange}
      unavailableCitationKeys={unavailableCitationKeys}
    />
  ),
}

export default function WorkspacePage() {
  return (
    <Workspace
      slots={slots}
      tabDragLayer={WorkspaceTabDragLayer}
      tabZoomBoundary={TabZoomBoundary}
    />
  )
}
