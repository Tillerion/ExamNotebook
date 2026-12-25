using Microsoft.Web.WebView2.Core;

namespace ExamNotebook;

internal enum ContextMenuEntryKind
{
    Command,
    Separator,
    Other,
}

internal readonly record struct ContextMenuEntry(string Name, ContextMenuEntryKind Kind);

internal readonly record struct ContextMenuFilterResult(
    IReadOnlyList<int> KeepIndices,
    bool ShouldSuppress);

internal static class ContextMenuPolicy
{
    internal static readonly IReadOnlySet<string> EditableAllowedCommands =
        new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "undo",
            "redo",
            "cut",
            "copy",
            "paste",
            "pasteAndMatchStyle",
            "selectAll",
        };

    internal static readonly IReadOnlySet<string> SelectionAllowedCommands =
        new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "copy",
            "selectAll",
        };

    internal static ContextMenuFilterResult Evaluate(
        bool isEditable,
        bool hasSelection,
        IReadOnlyList<ContextMenuEntry> items)
    {
        if (!isEditable && !hasSelection)
        {
            return new ContextMenuFilterResult(Array.Empty<int>(), ShouldSuppress: true);
        }

        var allowed = isEditable ? EditableAllowedCommands : SelectionAllowedCommands;
        var kept = new List<int>(items.Count);
        var commandCount = 0;
        var lastWasSeparator = false;

        for (var i = 0; i < items.Count; i++)
        {
            var entry = items[i];
            if (entry.Kind == ContextMenuEntryKind.Command)
            {
                if (!string.IsNullOrWhiteSpace(entry.Name) && allowed.Contains(entry.Name))
                {
                    kept.Add(i);
                    commandCount++;
                    lastWasSeparator = false;
                }
            }
            else if (entry.Kind == ContextMenuEntryKind.Separator)
            {
                if (commandCount > 0 && !lastWasSeparator)
                {
                    kept.Add(i);
                    lastWasSeparator = true;
                }
            }
            // Any Submenu, CheckBox, Radio, or Other item is strictly dropped.
        }

        // Remove trailing separator if nothing followed it.
        if (kept.Count > 0 && items[kept[^1]].Kind == ContextMenuEntryKind.Separator)
        {
            kept.RemoveAt(kept.Count - 1);
        }

        if (commandCount == 0)
        {
            return new ContextMenuFilterResult(Array.Empty<int>(), ShouldSuppress: true);
        }

        return new ContextMenuFilterResult(kept, ShouldSuppress: false);
    }

    internal static void Apply(CoreWebView2ContextMenuRequestedEventArgs e)
    {
        var target = e.ContextMenuTarget;
        var menuItems = e.MenuItems;

        var entries = new ContextMenuEntry[menuItems.Count];
        for (var i = 0; i < menuItems.Count; i++)
        {
            var item = menuItems[i];
            var kind = item.Kind switch
            {
                CoreWebView2ContextMenuItemKind.Command => ContextMenuEntryKind.Command,
                CoreWebView2ContextMenuItemKind.Separator => ContextMenuEntryKind.Separator,
                _ => ContextMenuEntryKind.Other,
            };
            entries[i] = new ContextMenuEntry(item.Name ?? string.Empty, kind);
        }

        var result = Evaluate(target.IsEditable, target.HasSelection, entries);
        if (result.ShouldSuppress)
        {
            menuItems.Clear();
            e.Handled = true;
            return;
        }

        var keepSet = new HashSet<int>(result.KeepIndices);
        for (var i = menuItems.Count - 1; i >= 0; i--)
        {
            if (!keepSet.Contains(i))
            {
                menuItems.RemoveAt(i);
            }
        }

        if (menuItems.Count == 0)
        {
            e.Handled = true;
        }
    }
}
