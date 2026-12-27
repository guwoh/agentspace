#!/usr/bin/env python3
"""AgentSpace Desktop: a local, file-based AI workspace."""
import argparse
import calendar
from datetime import date, datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog, font
import webbrowser

from agentspace import initialize, verify
from desktop_core import (AI_LINKS, MODES, TASK_MODES, compile_task, backup, create_demo, filter_projects, make_prompt, project_files,
                          load_feature_map, check_feature_map, find_features, feature_routes, make_feature_prompt,
                          read_text, registry, restore, root_path, save_skill, skills, calendar_events, save_calendar_event)
from devspace_gui import DevSpacePanel
from spatial_bridge import (ADAPTERS, DEFAULT_PORT, DEFAULT_TAILSCALE_HTTPS_PORT, SpatialBridge, SpatialBridgeError,
                            discover_spatial_dir, load_spatial_config, save_spatial_config,
                            set_tailscale_serve, tailscale_serve_status)

VERSION = "0.3.0-dev"


def open_folder(path):
    if sys.platform == "win32":
        os.startfile(str(path))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


class Desktop:
    def __init__(self, window, initial_root=""):
        self.window = window
        self.root = tk.StringVar(value=initial_root)
        self.project_id = tk.StringVar()
        self.provider = tk.StringVar(value="ChatGPT")
        self.mode = tk.StringVar(value="Resume")
        self.new_root = tk.StringVar()
        self.task_mode = tk.StringVar(value="Analysis")
        self.task_feature = tk.StringVar()
        self.task_tests = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Choose a private workspace to begin.")
        self.selected_file = None
        self.loaded_skill = None
        self.loaded_root = None
        self.projects = []
        self.skill_names = []
        self.demo_dir = None
        self.return_root = ""
        self.demo_active = False
        self.search = tk.StringVar()
        self.show_unregistered = tk.BooleanVar(value=False)
        self.font_size = 10
        spatial_cfg = load_spatial_config()
        detected_spatial = discover_spatial_dir()
        self.spatial_port = tk.StringVar(value=str(spatial_cfg.get("port", DEFAULT_PORT)))
        self.spatial_dir = tk.StringVar(value=str(detected_spatial) if detected_spatial else "")
        self.spatial_bridge = SpatialBridge(
            spatial_dir=self.spatial_dir.get() or None,
            port=spatial_cfg.get("port", DEFAULT_PORT),
        )
        self.spatial_rooms = []
        self.spatial_poll_job = None
        self.spatial_tab_index = 0
        self._setup_style()
        self._build()
        self.window.protocol("WM_DELETE_WINDOW", self.on_close)
        self.task_project = self.project_id.get()
        self.project_id.trace_add("write", lambda *_: self.on_task_project_changed())
        for var in (self.provider, self.mode, self.new_root, self.task_mode,
                    self.task_feature, self.task_tests):
            var.trace_add("write", lambda *_: self.invalidate_prompt())
        if hasattr(self, "task_text"):
            self.task_text.bind("<<Modified>>", self.on_task_modified)
        if hasattr(self, "skill_list"):
            self.skill_list.bind("<<ListboxSelect>>", lambda _: self.invalidate_prompt(), add="+")
        self.window.update_idletasks()
        self.fit_initial_window()
        self.search.trace_add("write", lambda *_: self.guard(self.render_projects))
        self.window.bind("<Control-plus>", lambda _: self.change_font(1))
        self.window.bind("<Control-equal>", lambda _: self.change_font(1))
        self.window.bind("<Control-minus>", lambda _: self.change_font(-1))
        self.window.bind("<Control-0>", lambda _: self.set_font(10))
        self.window.bind("<Control-f>", lambda _: self.focus_search())
        self.window.bind("<Control-Shift-T>", lambda _: self.guard(self.toggle_spatial_tailscale))
        self.window.bind("<Control-Shift-t>", lambda _: self.guard(self.toggle_spatial_tailscale))
        if initial_root:
            self.guard(self.refresh)

    def _setup_style(self):
        w = self.window
        w.title(f"AgentSpace Desktop · {VERSION}")
        w.geometry("1120x740")
        w.minsize(800, 540)
        w.configure(background="#eef2f6")
        style = ttk.Style(w)
        style.theme_use("clam")
        # Use app-owned named fonts: desktop settings can change TkDefaultFont
        # after startup, otherwise manual zoom is silently overridden.
        self.body_font = font.Font(root=w, font="TkDefaultFont")
        self.body_font.configure(size=self.font_size)
        self.mono_font = font.Font(root=w, font="TkFixedFont")
        self.mono_font.configure(size=self.font_size)
        self.heading_font = font.Font(root=w, font=self.body_font)
        self.heading_font.configure(size=17, weight="bold")
        self.bold_font = font.Font(root=w, font=self.body_font)
        self.bold_font.configure(weight="bold")
        style.configure(".", font=self.body_font, background="#eef2f6", foreground="#18273b")
        style.configure("TFrame", background="#eef2f6")
        style.configure("TNotebook", background="#eef2f6", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 8))
        style.configure("TButton", padding=(10, 7))
        style.configure("Accent.TButton", background="#315fbd", foreground="white", padding=(12, 9))
        style.map("Accent.TButton", background=[("active", "#244b9a")])
        style.configure("Heading.TLabel", font=self.heading_font)
        style.configure("Muted.TLabel", foreground="#52657b")
        style.configure("Treeview", rowheight=30, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=self.bold_font)
        style.configure("TEntry", fieldbackground="white")
        style.configure("TCombobox", fieldbackground="white")
        self.text_widgets = []

    def fit_initial_window(self):
        # The window manager may apply a larger text scale than tk scaling reports.
        # Size the initial window from measured font pixels, bounded by the screen.
        ratio = max(1.0, min(2.2, self.body_font.metrics("linespace") / 18))
        width = min(int(1120 * ratio), int(self.window.winfo_screenwidth() * .88))
        height = min(int(740 * ratio), int(self.window.winfo_screenheight() * .85))
        self.window.geometry(f"{max(800, width)}x{max(540, height)}")

    def guard(self, action):
        try:
            return action()
        except (OSError, ValueError, RuntimeError, tk.TclError) as exc:
            self.status.set("Operation not completed.")
            messagebox.showerror("AgentSpace", str(exc), parent=self.window)
        except Exception as exc:
            self.status.set("Operation not completed.")
            messagebox.showerror("AgentSpace", f"{type(exc).__name__}: {exc}", parent=self.window)

    def button(self, parent, label, callback, accent=False, **pack):
        widget = ttk.Button(parent, text=label, command=lambda: self.guard(callback),
                            style="Accent.TButton" if accent else "TButton")
        widget.pack(**pack)
        return widget

    def text_area(self, parent, readonly=False):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        widget = tk.Text(frame, wrap="word", undo=not readonly, font=self.mono_font, width=1, height=4,
                         bg="white", fg="#18273b", insertbackground="#18273b",
                         padx=12, pady=10, relief="flat", borderwidth=0)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        if readonly:
            widget.configure(state="disabled")
        self.text_widgets.append(widget)
        return widget

    def show_text(self, widget, content, readonly=True):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled" if readonly else "normal")

    def _build(self):
        top = ttk.Frame(self.window, padding=(18, 14))
        top.pack(fill="x")
        ttk.Label(top, text="AgentSpace", style="Heading.TLabel").pack(side="left")
        self.tagline = ttk.Label(top, text="Switch AI. Keep your progress.", style="Muted.TLabel")
        self.tagline.pack(side="left", padx=8)
        self.button(top, "Open folder", self.open_workspace, side="right", padx=3)
        self.demo_button = self.button(top, "Try demo", self.toggle_demo, side="right", padx=3)
        self.button(top, "Refresh", self.refresh, side="right", padx=3)
        bar = ttk.Frame(self.window, padding=(18, 0, 18, 12))
        bar.pack(fill="x")
        ttk.Label(bar, text="Workspace").pack(side="left", padx=(0, 8))
        ttk.Entry(bar, textvariable=self.root).pack(side="left", fill="x", expand=True)
        self.button(bar, "Browse", self.browse, side="left", padx=5)
        self.button(bar, "Initialize", self.init_workspace, side="left")
        tabs = self.tabs = ttk.Notebook(self.window, width=1, height=1)
        tabs.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self.page_views = []
        for label, builder in (
            ("Control Hub", self.build_spatial),
            ("DevSpace & MCP", self.build_devspace),
            ("Projects & Prompt", self.build_projects_and_prompt),
            ("Calendar", self.build_calendar),
            ("Backup", self.build_backup),
        ):
            shell = ttk.Frame(tabs)
            tabs.add(shell, text=label)
            canvas = tk.Canvas(shell, bg="#eef2f6", highlightthickness=0, borderwidth=0)
            scroll = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
            horizontal = ttk.Scrollbar(shell, orient="horizontal", command=canvas.xview)
            canvas.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
            shell.rowconfigure(0, weight=1)
            shell.columnconfigure(0, weight=1)
            canvas.grid(row=0, column=0, sticky="nsew")
            scroll.grid(row=0, column=1, sticky="ns")
            horizontal.grid(row=1, column=0, sticky="ew")
            page = ttk.Frame(canvas, padding=14)
            handle = canvas.create_window((0, 0), window=page, anchor="nw")
            builder(page)
            self.page_views.append((canvas, page, handle))
            canvas.bind("<Configure>", lambda _, c=canvas, p=page, h=handle: self.fit_page(c, p, h))
            page.bind("<Configure>", lambda _, c=canvas, p=page, h=handle: self.fit_page(c, p, h))
            canvas.bind("<MouseWheel>", lambda e, c=canvas: c.yview_scroll(-1 if e.delta > 0 else 1, "units"))
            canvas.bind("<Button-4>", lambda e, c=canvas: c.yview_scroll(-1, "units"))
            canvas.bind("<Button-5>", lambda e, c=canvas: c.yview_scroll(1, "units"))
            if label=="Calendar":
                self.calendar_canvas=canvas
                self.calendar_page=page
                self.bind_calendar_wheel(canvas)
        self.tabs.bind("<<NotebookTabChanged>>", self.on_tab_changed)
        self.status_label = ttk.Label(self.window, textvariable=self.status, style="Muted.TLabel",
                                      padding=(18, 5, 18, 12))
        self.status_label.pack(side="bottom", fill="x", before=tabs)
        self.window.bind("<Configure>", self.on_resize, add="+")

    def fit_page(self, canvas, page, handle):
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 2 or height < 2:
            return
        needed = max(height, page.winfo_reqheight())
        needed_width = max(width, page.winfo_reqwidth())
        if int(float(canvas.itemcget(handle, "width") or 0)) != needed_width:
            canvas.itemconfigure(handle, width=needed_width)
        if int(float(canvas.itemcget(handle, "height") or 0)) != needed:
            canvas.itemconfigure(handle, height=needed)
        canvas.configure(scrollregion=(0, 0, needed_width, needed))

    def on_resize(self, event):
        if event.widget != self.window:
            return
        width = event.width
        if width < 1000 or self.font_size >= 14:
            self.tagline.pack_forget()
        elif not self.tagline.winfo_manager():
            self.tagline.pack(side="left", padx=8)
        self.guide.configure(wraplength=max(250, width - 100))
        self.summary.configure(wraplength=max(250, width - 100))
        self.status_label.configure(wraplength=max(250, width - 70))
        for canvas, page, handle in self.page_views:
            self.fit_page(canvas, page, handle)

    @staticmethod
    def wheel_units(event):
        if getattr(event,"num",None)==4:return -1
        if getattr(event,"num",None)==5:return 1
        delta=getattr(event,"delta",0)
        return (-1 if delta>0 else 1)*max(1,abs(delta)//120) if delta else 0

    def scroll_calendar(self,event):
        units=self.wheel_units(event)
        if not units:return "break"
        widget=event.widget
        target=None
        while widget is not None:
            if widget in (self.calendar_tree,self.calendar_notes):
                target=widget
                break
            widget=getattr(widget,"master",None)
        if target is not None:
            first,last=target.yview()
            if (units<0 and first>0) or (units>0 and last<1):
                target.yview_scroll(units,"units")
                return "break"
        self.calendar_canvas.yview_scroll(units,"units")
        return "break"

    def bind_calendar_wheel(self,widget):
        for sequence in ("<MouseWheel>","<Button-4>","<Button-5>"):
            widget.bind(sequence,self.scroll_calendar)
        for child in widget.winfo_children():
            self.bind_calendar_wheel(child)

    def build_calendar(self, page):
        ttk.Label(page,text="Calendar · Lịch hẹn",style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page,text="Private workspace · local dates and times · blank time = not agreed · no automatic alarm",
                  style="Muted.TLabel",wraplength=740).pack(anchor="w",pady=(4,10))
        self.calendar_month=date.today().replace(day=1)
        self.calendar_day=None
        self.calendar_rows=[]
        self.calendar_title=tk.StringVar()
        self.calendar_summary=tk.StringVar(value="Choose a workspace")
        bar=ttk.Frame(page);bar.pack(fill="x")
        self.button(bar,"‹",lambda:self.move_calendar(-1),side="left")
        ttk.Label(bar,textvariable=self.calendar_title,style="Heading.TLabel").pack(side="left",padx=10)
        self.button(bar,"›",lambda:self.move_calendar(1),side="left")
        self.button(bar,"Today",self.calendar_today,side="left",padx=5)
        self.button(bar,"Add event",lambda:self.edit_calendar(),accent=True,side="right")
        self.button(bar,"Refresh",self.refresh_calendar,side="right",padx=5)
        self.calendar_grid=ttk.Frame(page);self.calendar_grid.pack(fill="x",pady=8)
        for col in range(7):self.calendar_grid.columnconfigure(col,weight=1)
        ttk.Label(page,textvariable=self.calendar_summary,style="Muted.TLabel").pack(anchor="w",pady=4)
        event_list=ttk.Frame(page);event_list.pack(fill="x")
        self.calendar_tree=ttk.Treeview(event_list,columns=("date","time","title","project","status"),
                                      show="headings",selectmode="browse",height=5)
        list_scroll=ttk.Scrollbar(event_list,orient="vertical",command=self.calendar_tree.yview)
        self.calendar_tree.configure(yscrollcommand=list_scroll.set)
        list_scroll.pack(side="right",fill="y")
        for col,label,width in (("date","Date",105),("time","Time",95),("title","Appointment",260),
                                ("project","Project",140),("status","Status",90)):
            self.calendar_tree.heading(col,text=label)
            self.calendar_tree.column(col,width=width,minwidth=60,stretch=col=="title")
        self.calendar_tree.pack(side="left",fill="both",expand=True)
        self.calendar_tree.bind("<<TreeviewSelect>>",lambda _:self.show_calendar_detail())
        self.calendar_tree.bind("<Double-1>",lambda _:self.guard(lambda:self.edit_calendar(self.selected_calendar())))
        buttons=ttk.Frame(page);buttons.pack(fill="x",pady=5)
        self.button(buttons,"Edit",lambda:self.edit_calendar(self.selected_calendar()),side="left")
        self.button(buttons,"Mark done",lambda:self.calendar_status("done"),side="left",padx=4)
        self.button(buttons,"Cancel event",lambda:self.calendar_status("cancelled"),side="left")
        self.button(buttons,"Show month",lambda:self.select_calendar_day(None),side="right")
        detail=ttk.LabelFrame(page,text="Event details",padding=8)
        detail.pack(fill="both",expand=True,pady=(6,4))
        self.calendar_detail_title=tk.StringVar(value="Select an event to read its notes.")
        self.calendar_detail_meta=tk.StringVar()
        ttk.Label(detail,textvariable=self.calendar_detail_title,font=self.bold_font,wraplength=620).pack(anchor="w")
        ttk.Label(detail,textvariable=self.calendar_detail_meta,style="Muted.TLabel",wraplength=620).pack(anchor="w",pady=(2,5))
        self.calendar_notes=self.text_area(detail,readonly=True)
        self.calendar_notes.configure(font=self.body_font,height=6,spacing1=2,spacing3=3)
        self.calendar_notes.tag_configure("bullet",lmargin1=8,lmargin2=24)
        ttk.Label(page,text="Events remain in your private calendar.json, including completed and cancelled entries.",
                  style="Muted.TLabel",wraplength=740).pack(anchor="w",pady=4)
        self.render_calendar()

    def move_calendar(self,delta):
        m=self.calendar_month.year*12+self.calendar_month.month-1+delta
        y,month=divmod(m,12)
        self.calendar_month=date(y,month+1,1);self.calendar_day=None;self.refresh_calendar()

    def calendar_today(self):
        self.calendar_month=date.today().replace(day=1);self.calendar_day=None;self.refresh_calendar()

    def select_calendar_day(self,day):
        self.calendar_day=day;self.render_calendar()

    def refresh_calendar(self):
        self.calendar_rows=calendar_events(self.active_root()) if self.loaded_root is not None else []
        self.render_calendar()

    def render_calendar(self):
        month=self.calendar_month
        self.calendar_title.set(month.strftime("%B %Y"))
        for widget in self.calendar_grid.winfo_children():widget.destroy()
        for col,name in enumerate(("Mon","Tue","Wed","Thu","Fri","Sat","Sun")):
            ttk.Label(self.calendar_grid,text=name,anchor="center").grid(row=0,column=col,sticky="ew",padx=2,pady=2)
        for row,week in enumerate(calendar.monthcalendar(month.year,month.month),1):
            for col,number in enumerate(week):
                if not number:continue
                day=month.replace(day=number).isoformat()
                count=sum(e["date"]==day and e["status"]=="planned" for e in self.calendar_rows)
                label=str(number)+(" • "+str(count) if count else "")
                style="Accent.TButton" if day==self.calendar_day or day==date.today().isoformat() else "TButton"
                ttk.Button(self.calendar_grid,text=label,style=style,
                           command=lambda d=day:self.guard(lambda:self.select_calendar_day(d))).grid(
                               row=row,column=col,sticky="ew",padx=2,pady=2)
        previous=self.calendar_tree.selection()
        self.calendar_tree.delete(*self.calendar_tree.get_children())
        visible=[e for e in self.calendar_rows if e["date"].startswith(month.isoformat()[:7])
                 and (self.calendar_day is None or e["date"]==self.calendar_day)]
        for e in visible:
            self.calendar_tree.insert("","end",iid=e["id"],values=(e["date"],e["time"] or "Not set",
                e["title"],e["project"] or "—",e["status"]))
        if previous and self.calendar_tree.exists(previous[0]):
            self.calendar_tree.selection_set(previous[0])
            self.calendar_tree.see(previous[0])
        elif len(visible)==1:
            self.calendar_tree.selection_set(visible[0]["id"])
        self.show_calendar_detail()
        if hasattr(self,"calendar_canvas"):
            self.bind_calendar_wheel(self.calendar_page)
        self.calendar_summary.set(f"{self.calendar_day or month.strftime('%B %Y')} · {len(visible)} event(s)" +
            (" · no workspace loaded" if self.loaded_root is None else ""))

    def show_calendar_detail(self):
        selected=self.calendar_tree.selection()
        event=next((e for e in self.calendar_rows if selected and e["id"]==selected[0]),None)
        self.calendar_detail_title.set(event["title"] if event else "Select an event to read its notes.")
        self.calendar_detail_meta.set(
            f'{event["date"]} · {event["time"] or "Time not set"} · {event["project"] or "No project"} · {event["status"]}'
            if event else "")
        self.show_text(self.calendar_notes,(event["notes"] or "No notes.") if event else "")
        if event:
            for line_no,line in enumerate(event["notes"].splitlines(),1):
                if line.lstrip().startswith(("• ","- ","* ")):
                    self.calendar_notes.tag_add("bullet",f"{line_no}.0",f"{line_no}.end+1c")
        self.calendar_notes.yview_moveto(0)

    def selected_calendar(self):
        selected=self.calendar_tree.selection()
        if not selected:raise ValueError("Select a calendar event first.")
        return next(e for e in self.calendar_rows if e["id"]==selected[0])

    def edit_calendar(self,event=None):
        root=self.active_root()
        if event is None:
            event=dict(id=None,date=self.calendar_day or date.today().isoformat(),time="",title="",
                       project=self.project_id.get(),notes="",status="planned")
        dialog=tk.Toplevel(self.window);dialog.title("Calendar event")
        dialog.transient(self.window)
        dialog.geometry(f"{min(780,int(dialog.winfo_screenwidth()*.9))}x{min(580,int(dialog.winfo_screenheight()*.85))}")
        form=ttk.Frame(dialog,padding=16);form.pack(fill="both",expand=True)
        form.columnconfigure(1,weight=1)
        form.rowconfigure(5,weight=1)
        fields={}
        for row,(key,label) in enumerate((("title","Title"),("date","Date (YYYY-MM-DD)"),
                ("time","Time (HH:MM or blank)"),("project","Project (optional)"),
                ("status","Status"),("notes","Notes"))):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky="nw" if key=="notes" else "w",pady=4,padx=(0,10))
            if key=="notes":
                notes_frame=ttk.Frame(form)
                notes_frame.grid(row=row,column=1,sticky="nsew",pady=4)
                notes=tk.Text(notes_frame,wrap="word",undo=True,font=self.body_font,width=1,height=8,
                              bg="white",fg="#18273b",padx=8,pady=8)
                scroll=ttk.Scrollbar(notes_frame,orient="vertical",command=notes.yview)
                notes.configure(yscrollcommand=scroll.set)
                scroll.pack(side="right",fill="y")
                notes.pack(side="left",fill="both",expand=True)
                notes.insert("1.0",event[key])
                def scroll_notes(e):
                    notes.yview_scroll(self.wheel_units(e),"units")
                    return "break"
                for sequence in ("<MouseWheel>","<Button-4>","<Button-5>"):
                    notes.bind(sequence,scroll_notes)
                continue
            var=fields[key]=tk.StringVar(master=dialog,value=event[key])
            if key=="project":
                widget=ttk.Combobox(form,textvariable=var,values=[""]+[p["id"] for p in self.projects],state="readonly")
            elif key=="status":
                widget=ttk.Combobox(form,textvariable=var,values=["planned","done","cancelled"],state="readonly")
            else:widget=ttk.Entry(form,textvariable=var,width=45)
            widget.grid(row=row,column=1,sticky="ew",pady=4)
        def submit():
            if self.active_root()!=root:raise ValueError("Workspace changed.")
            result=save_calendar_event(root,event_id=event["id"],**{k:v.get() for k,v in fields.items() if k!="date"},
                                      day=fields["date"].get(),notes=notes.get("1.0","end-1c"))
            self.calendar_month=date.fromisoformat(result["date"]).replace(day=1)
            self.calendar_day=result["date"]
            self.refresh_calendar()
            self.calendar_tree.selection_set(result["id"])
            self.calendar_tree.see(result["id"])
            self.show_calendar_detail()
            dialog.destroy()
            self.status.set("Calendar event saved locally. No reminder scheduled.")
        ttk.Button(form,text="Save",style="Accent.TButton",command=lambda:self.guard(submit)).grid(row=6,column=1,sticky="e",pady=8)
        ttk.Button(form,text="Close",command=dialog.destroy).grid(row=6,column=0,sticky="w",pady=8)
        dialog.bind("<Escape>",lambda _:dialog.destroy())
        dialog.protocol("WM_DELETE_WINDOW",dialog.destroy)
        # Wayland/X11 may map a new transient asynchronously. Grab only after
        # the fully constructed dialog is visible, not immediately on creation.
        try:
            dialog.update_idletasks()
            if not dialog.winfo_viewable():
                dialog.wait_visibility()
            dialog.grab_set()
            notes.focus_set()
        except tk.TclError:
            if dialog.winfo_exists():
                dialog.destroy()
                raise

    def calendar_status(self,status):
        event=self.selected_calendar()
        if status=="cancelled" and not messagebox.askyesno("Calendar","Cancel this appointment? It will remain in history.",parent=self.window):
            return
        save_calendar_event(self.active_root(),event["title"],event["date"],event["time"],
                            event["project"],event["notes"],status,event["id"])
        self.refresh_calendar()

    def build_projects(self, page):
        ttk.Label(page, text="Your projects", style="Heading.TLabel").pack(anchor="w")
        self.summary = ttk.Label(page, text="No workspace loaded.", style="Muted.TLabel")
        self.summary.pack(anchor="w", pady=(4, 8))
        self.guide = ttk.Label(page, text="1. Choose or initialize a private workspace.  2. Try demo or start a project.\n3. Copy the prompt into an AI with authorized file access.",
                               style="Muted.TLabel", wraplength=720)
        self.guide.pack(anchor="w", pady=(0, 10))
        search_row = ttk.Frame(page)
        search_row.pack(fill="x", pady=(0, 8))
        ttk.Label(search_row, text="Find project").pack(side="left")
        self.search_entry = ttk.Entry(search_row, textvariable=self.search)
        self.search_entry.pack(side="left", fill="x", expand=True, padx=8)
        self.button(search_row, "Clear", lambda: self.search.set(""), side="left")
        ttk.Checkbutton(search_row, text="Show folder-only", variable=self.show_unregistered,
                        command=lambda: self.guard(self.render_projects)).pack(side="right", padx=6)
        self.project_count = ttk.Label(page, text="", style="Muted.TLabel")
        self.project_count.pack(anchor="w", pady=(0, 4))
        tree_frame = ttk.Frame(page)
        tree_frame.pack(fill="both", expand=True)
        columns = ("name", "session", "state")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="tree headings", selectmode="browse", height=5)
        self.tree.heading("#0", text="Project ID")
        self.tree.column("#0", width=170, minwidth=100)
        for col, label, width in zip(columns, ("Name / scope", "Latest session", "Registry"),
                                     (230, 155, 100)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=80)
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-Button-1>", lambda _: self.guard(lambda: self.switch_prompt("Resume")))
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.guard(self.select_project))
        buttons = ttk.Frame(page)
        buttons.pack(fill="x", pady=(12, 0))
        actions = (("Copy resume prompt", self.quick_resume, True),
                   ("Start project", lambda: self.switch_prompt("Resume"), False),
                   ("New project", self.new_project, False),
                   ("Check context", self.check_context, False))
        for i, (label, callback, accent) in enumerate(actions):
            ttk.Button(buttons, text=label, command=lambda cb=callback: self.guard(cb),
                       style="Accent.TButton" if accent else "TButton").grid(
                           row=i // 3, column=i % 3, sticky="ew", padx=3, pady=3)
        for i in range(3):
            buttons.columnconfigure(i, weight=1)

    def build_prompt(self, page):
        ttk.Label(page, text="Generate a prompt", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page, text="Select a project and action. Copy into an authorized AI session.",
                  style="Muted.TLabel", wraplength=620).pack(anchor="w", pady=(4, 8))
        row = ttk.Frame(page)
        row.pack(fill="x", pady=4)
        for label, var, values, width in (("Project ID", self.project_id, [], 12),
                                          ("AI", self.provider, list(AI_LINKS), 10),
                                          ("Action", self.mode, MODES, 12)):
            group = ttk.Frame(row)
            group.pack(side="left", fill="x", expand=True, padx=(0, 10))
            ttk.Label(group, text=label).pack(anchor="w")
            combo = ttk.Combobox(group, textvariable=var, values=values, width=width,
                                 state="normal" if var == self.project_id else "readonly")
            combo.pack(fill="x")
            if var == self.project_id:
                self.project_combo = combo
                combo.bind("<<ComboboxSelected>>", lambda _: self.guard(self.choose_prompt_project))
            else:
                combo.bind("<<ComboboxSelected>>", lambda _: self.show_text(self.prompt_text, ""))
        new = ttk.Frame(page)
        new.pack(fill="x", pady=5)
        ttk.Label(new, text="Project root (new project only)").pack(side="left")
        ttk.Entry(new, textvariable=self.new_root).pack(side="left", fill="x", expand=True, padx=8)
        self.button(new, "Browse", self.browse_new_root, side="left")
        task = ttk.LabelFrame(page, text="Compile task — local, no AI API", padding=8)
        task.pack(fill="x", pady=5)
        options = ttk.Frame(task)
        options.pack(fill="x")
        ttk.Combobox(options, textvariable=self.task_mode, values=TASK_MODES,
                     state="readonly", width=16).pack(side="left")
        ttk.Label(options, text="Feature ID (optional)").pack(side="left", padx=8)
        ttk.Entry(options, textvariable=self.task_feature, width=18).pack(side="left", fill="x", expand=True)
        ttk.Checkbutton(task, text="Include verification requirements", variable=self.task_tests).pack(anchor="w")
        self.task_text = tk.Text(task, height=3, wrap="word")
        self.task_text.pack(fill="x", pady=4)
        ttk.Label(task, text="Enter a task, then select Compile task above. Review before copying.",
                  wraplength=620).pack(anchor="w")
        ttk.Label(page, text="Optional skills — select one or more in the Skills tab.",
                  style="Muted.TLabel").pack(anchor="w", pady=6)
        buttons = ttk.Frame(page)
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        self.prompt_text = self.text_area(page, readonly=True)
        for i, (label, callback) in enumerate((("Generate & copy", self.copy_prompt),
                                                ("Preview", self.generate), ("Open AI", self.open_ai))):
            ttk.Button(buttons, text=label, command=lambda cb=callback: self.guard(cb),
                       style="Accent.TButton" if i == 0 else "TButton").grid(
                           row=0, column=i, sticky="ew", padx=3, pady=3)
            buttons.columnconfigure(i, weight=1)

    def build_projects_and_prompt(self, page):
        top_section = ttk.Frame(page)
        top_section.pack(fill="both", expand=True, pady=(0, 10))
        self.build_projects(top_section)
        ttk.Separator(page).pack(fill="x", pady=10)
        bottom_section = ttk.Frame(page)
        bottom_section.pack(fill="both", expand=True)
        self.build_prompt(bottom_section)

    def build_devspace(self, page):
        self.devspace_panel = DevSpacePanel(
            page,
            body_font=self.body_font,
            status_callback=self.status.set,
        )
        self.devspace_panel.pack(fill="both", expand=True)

    def build_history(self, page):
        ttk.Label(page, text="Context and session history", style="Heading.TLabel").pack(anchor="w", pady=(0, 12))
        paned = ttk.Panedwindow(page, orient="horizontal")
        paned.pack(fill="both", expand=True)
        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=1)
        paned.add(right, weight=4)
        self.history = tk.Listbox(left, exportselection=False, width=20, height=4, font=self.body_font, bg="white", relief="flat")
        self.history.pack(fill="both", expand=True)
        self.history.bind("<<ListboxSelect>>", lambda _: self.guard(self.view_history))
        self.context_text = self.text_area(right, readonly=True)
        ttk.Label(page, text="Saved snapshots are read-only here. Save through the AI workflow.",
                  style="Muted.TLabel").pack(anchor="w", pady=(10, 0))

    def build_skills(self, page):
        ttk.Label(page, text="Personal skills", style="Heading.TLabel").pack(anchor="w", pady=(0, 4))
        ttk.Label(page, text="Explicit selection adds skill file paths to generated prompts. No automatic execution.",
                  style="Muted.TLabel", wraplength=620).pack(anchor="w", pady=(0, 8))
        paned = ttk.Panedwindow(page, orient="horizontal")
        paned.pack(fill="both", expand=True)
        left = ttk.Frame(paned)
        right = ttk.Frame(paned)
        paned.add(left, weight=1)
        paned.add(right, weight=4)
        self.skill_list = tk.Listbox(left, selectmode="extended", exportselection=False, width=20, height=4, font=self.body_font, bg="white", relief="flat")
        self.skill_list.pack(fill="both", expand=True)
        self.skill_list.bind("<Double-Button-1>", lambda _: self.guard(self.load_skill))
        self.skill_editor = self.text_area(right)
        self.skill_title = ttk.Label(right, text="No skill open.", style="Muted.TLabel")
        self.skill_title.pack(anchor="w", pady=5)
        buttons = ttk.Frame(page)
        buttons.pack(fill="x", pady=10)
        self.button(buttons, "Open selected", self.load_skill, side="left")
        self.button(buttons, "New skill", self.new_skill, side="left", padx=6)
        self.button(buttons, "Save skill", self.write_skill, True, side="left", padx=6)

    def build_features(self, page):
        ttk.Label(page, text="Feature map", style="Heading.TLabel").pack(anchor="w")
        self.map_status = ttk.Label(page, text="Select a project first.", wraplength=620, style="Muted.TLabel")
        self.map_status.pack(anchor="w", pady=6)
        self.feature_query = tk.StringVar()
        search = ttk.Entry(page, textvariable=self.feature_query)
        search.pack(fill="x", pady=4)
        self.feature_query.trace_add("write", lambda *_: self.guard(self.render_features))
        self.feature_list = tk.Listbox(page, height=4, exportselection=False, font=self.body_font)
        self.feature_list.pack(fill="x", pady=5)
        self.feature_list.bind("<<ListboxSelect>>", lambda _: self.guard(self.show_feature))
        actions = ttk.Frame(page)
        actions.pack(fill="x", pady=5)
        self.button(actions, "Validate / reload", self.reload_features, side="left")
        self.button(actions, "Copy focused prompt", self.copy_feature, True, side="left", padx=6)
        self.feature_detail = self.text_area(page, readonly=True)
        self.feature_info = None
        self.feature_rows = []
        self.feature_key = None

    def on_tab_changed(self, event):
        selected = self.tabs.index(self.tabs.select())
        if selected == 3:
            self.guard(self.refresh_calendar)
        if selected == self.spatial_tab_index:
            self.sync_spatial_project()
            self.guard(self.refresh_spatial)
        else:
            self.stop_spatial_polling()

    def build_spatial(self, page):
        ttk.Label(page, text="Control Hub · Spatial Office & Tailscale", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(
            page,
            text="Start/stop the local Spatial Engine, toggle Tailscale Remote (Ctrl+Shift+T), and launch agents. Use the Web Office for live rooms, terminals & approvals.",
            style="Muted.TLabel",
            wraplength=760,
        ).pack(anchor="w", pady=(4, 10))

        # Engine directory & port bar
        cfg_row = ttk.Frame(page)
        cfg_row.pack(fill="x", pady=(0, 6))
        ttk.Label(cfg_row, text="Engine folder").pack(side="left", padx=(0, 6))
        ttk.Entry(cfg_row, textvariable=self.spatial_dir).pack(side="left", fill="x", expand=True)
        self.button(cfg_row, "Browse", self.browse_spatial_dir, side="left", padx=5)
        ttk.Label(cfg_row, text="Port").pack(side="left", padx=(6, 4))
        ttk.Entry(cfg_row, textvariable=self.spatial_port, width=7).pack(side="left")

        # Engine control bar
        ctrl = ttk.Frame(page)
        ctrl.pack(fill="x", pady=(0, 6))
        self.spatial_badge = ttk.Label(ctrl, text="Stopped · http://127.0.0.1:47831/", font=self.bold_font)
        self.spatial_badge.pack(side="left", padx=(0, 12))
        self.button(ctrl, "Start Engine", self.start_spatial_engine, True, side="left", padx=3)
        self.button(ctrl, "Stop Engine", self.stop_spatial_engine, side="left", padx=3)
        self.button(ctrl, "Open Isometric Office", self.open_spatial_office, side="left", padx=3)
        self.button(ctrl, "Refresh", self.refresh_spatial, side="right", padx=3)

        # Tailscale Remote Access bar (tailnet-only HTTPS toggle + Ctrl+Shift+T shortcut)
        ts_bar = ttk.Frame(page)
        ts_bar.pack(fill="x", pady=(0, 12))
        self.spatial_tailscale_state = {"available": False, "active": False, "url": ""}
        self.spatial_ts_badge = ttk.Label(ts_bar, text="Tailscale Remote: Checking...", style="Muted.TLabel")
        self.spatial_ts_badge.pack(side="left", padx=(0, 10))
        self.spatial_ts_toggle_btn = ttk.Button(
            ts_bar,
            text="Tailscale ON (Ctrl+Shift+T)",
            command=lambda: self.guard(self.toggle_spatial_tailscale),
        )
        self.spatial_ts_toggle_btn.pack(side="left", padx=3)
        self.spatial_ts_copy_btn = ttk.Button(
            ts_bar,
            text="Copy Tailscale URL",
            state="disabled",
            command=lambda: self.guard(self.copy_spatial_tailscale_url),
        )
        self.spatial_ts_copy_btn.pack(side="left", padx=3)
        self.spatial_ts_open_btn = ttk.Button(
            ts_bar,
            text="Open Remote",
            state="disabled",
            command=lambda: self.guard(self.open_spatial_tailscale_url),
        )
        self.spatial_ts_open_btn.pack(side="left", padx=3)

        # Quick Launch Agent Room (defaults to agy-work)
        launch_box = ttk.LabelFrame(page, text="Quick Launch Agent Room", padding=10)
        launch_box.pack(fill="x", pady=(0, 10))
        self.spatial_project_label = ttk.Label(
            launch_box,
            text="Active project: (none selected — choose one in Projects & Prompt tab or set a workspace path below)",
            style="Muted.TLabel",
            wraplength=740,
        )
        self.spatial_project_label.pack(anchor="w", pady=(0, 6))

        form_row1 = ttk.Frame(launch_box)
        form_row1.pack(fill="x", pady=2)
        self.spatial_room_name = tk.StringVar(value="Work Agent")
        self.spatial_adapter = tk.StringVar(value="agy-work")
        self.spatial_cwd = tk.StringVar(value="")
        self.spatial_task = tk.StringVar(value="")

        ttk.Label(form_row1, text="Room Name").pack(side="left", padx=(0, 4))
        ttk.Entry(form_row1, textvariable=self.spatial_room_name, width=22).pack(side="left", padx=(0, 10))
        ttk.Label(form_row1, text="Adapter").pack(side="left", padx=(0, 4))
        adapter_combo = ttk.Combobox(
            form_row1,
            textvariable=self.spatial_adapter,
            values=list(ADAPTERS),
            state="readonly",
            width=11,
        )
        adapter_combo.pack(side="left", padx=(0, 10))
        ttk.Label(form_row1, text="Initial Task (optional)").pack(side="left", padx=(0, 4))
        ttk.Entry(form_row1, textvariable=self.spatial_task).pack(side="left", fill="x", expand=True)

        form_row2 = ttk.Frame(launch_box)
        form_row2.pack(fill="x", pady=(6, 0))
        ttk.Label(form_row2, text="Workspace").pack(side="left", padx=(0, 6))
        ttk.Entry(form_row2, textvariable=self.spatial_cwd).pack(side="left", fill="x", expand=True)
        self.button(form_row2, "Browse", self.browse_spatial_cwd, side="left", padx=5)
        self.button(form_row2, "+ Launch Project Room", self.launch_spatial_project_room, True, side="left", padx=(4, 0))

        self.spatial_rooms_summary = ttk.Label(
            page,
            text="Active Rooms: 0 · Open Isometric Office to manage multi-floor rooms, terminals & approvals.",
            style="Muted.TLabel",
            wraplength=760,
        )
        self.spatial_rooms_summary.pack(anchor="w", pady=(4, 0))

    def _sync_bridge_settings(self):
        port_raw = self.spatial_port.get().strip() or str(DEFAULT_PORT)
        try:
            port_val = int(port_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid Spatial Engine port: {port_raw}") from exc
        if port_val < 1 or port_val > 65535:
            raise ValueError("Spatial Engine port must be between 1 and 65535.")
        if self.spatial_bridge.port != port_val:
            self.spatial_bridge.port = port_val
            self.spatial_bridge._token = None
        dir_raw = self.spatial_dir.get().strip()
        if dir_raw and str(self.spatial_bridge.spatial_dir or "") != str(Path(dir_raw).expanduser()):
            try:
                self.spatial_bridge.set_spatial_dir(dir_raw, persist=False)
            except SpatialBridgeError:
                pass
        if self.loaded_root is not None:
            self.spatial_bridge.set_agentspace_root(self.loaded_root)

    def _resolve_active_project_cwd(self):
        pid = self.project_id.get().strip()
        if pid and self.loaded_root is not None:
            proj = next((p for p in self.projects if p["id"] == pid), None)
            if proj and proj.get("root"):
                candidate = Path(proj["root"]).expanduser()
                if not candidate.is_absolute():
                    candidate = self.loaded_root / candidate
                return str(candidate.resolve()), proj
            return str(self.loaded_root), proj
        if self.loaded_root is not None:
            return str(self.loaded_root), None
        return "", None

    def sync_spatial_project(self):
        if not hasattr(self, "spatial_project_label"):
            return
        cwd, proj = self._resolve_active_project_cwd()
        pid = self.project_id.get().strip()
        prev_pid = getattr(self, "_last_synced_spatial_pid", None)
        if pid and proj:
            self.spatial_project_label.configure(
                text=f"Active project: {pid} ({proj['name']}) · {cwd}"
            )
            if pid != prev_pid:
                self._last_synced_spatial_pid = pid
                self.spatial_cwd.set(cwd)
                self.spatial_room_name.set(f"{pid} ({self.spatial_adapter.get()})")
        elif cwd:
            self.spatial_project_label.configure(
                text=f"Active workspace: {cwd} (select a project in Projects & Prompt tab to bind a project root)"
            )
            if not self.spatial_cwd.get().strip():
                self.spatial_cwd.set(cwd)
        else:
            self.spatial_project_label.configure(
                text="Active project: (none selected — choose one in Projects & Prompt tab or set a workspace path below)"
            )

    def browse_spatial_dir(self):
        chosen = filedialog.askdirectory(parent=self.window, title="Select Spatial AgentSpace directory")
        if not chosen:
            return
        resolved = self.spatial_bridge.set_spatial_dir(chosen, persist=True)
        self.spatial_dir.set(str(resolved))
        self.status.set(f"Spatial Engine directory saved: {resolved}")

    def browse_spatial_cwd(self):
        chosen = filedialog.askdirectory(parent=self.window, title="Select room workspace directory")
        if chosen:
            self.spatial_cwd.set(chosen)

    def start_spatial_engine(self):
        self._sync_bridge_settings()
        dir_raw = self.spatial_dir.get().strip()
        if dir_raw:
            self.spatial_bridge.set_spatial_dir(dir_raw, persist=True)
        save_spatial_config(port=self.spatial_bridge.port)
        self.status.set("Starting Spatial Engine on loopback...")
        self.window.update_idletasks()
        st = self.spatial_bridge.start_engine(
            port=self.spatial_bridge.port,
            demo=False,
            agentspace_root=self.loaded_root,
        )
        self.refresh_spatial()
        self.status.set(f"Spatial Engine running at {st['url']}")

    def stop_spatial_engine(self):
        self._sync_bridge_settings()
        self.stop_spatial_polling()
        self.spatial_bridge.stop_engine()
        self.refresh_spatial()
        self.status.set("Spatial Engine stopped.")

    def open_spatial_office(self):
        self._sync_bridge_settings()
        webbrowser.open(self.spatial_bridge.dashboard_url())
        self.status.set(f"Opened {self.spatial_bridge.dashboard_url()} in browser.")

    def refresh_spatial_tailscale(self):
        if not hasattr(self, "spatial_ts_badge"):
            return
        st = tailscale_serve_status(
            https_port=DEFAULT_TAILSCALE_HTTPS_PORT,
            target_port=self.spatial_bridge.port or DEFAULT_PORT,
        )
        self.spatial_tailscale_state = st
        if not st.get("available"):
            self.spatial_ts_badge.configure(text="Tailscale Remote: CLI not installed")
            self.spatial_ts_toggle_btn.configure(text="Tailscale Unavailable", state="disabled")
            self.spatial_ts_copy_btn.configure(state="disabled")
            self.spatial_ts_open_btn.configure(state="disabled")
            return
        url = st.get("url") or ""
        if st.get("active"):
            self.spatial_ts_badge.configure(text=f"Tailscale Remote: ON · {url or 'tailnet'}")
            self.spatial_ts_toggle_btn.configure(text="Turn Tailscale OFF (Ctrl+Shift+T)", state="normal")
            self.spatial_ts_copy_btn.configure(state="normal" if url else "disabled")
            self.spatial_ts_open_btn.configure(state="normal" if url else "disabled")
        else:
            self.spatial_ts_badge.configure(text="Tailscale Remote: OFF (local 127.0.0.1 only)")
            self.spatial_ts_toggle_btn.configure(text="Turn Tailscale ON (Ctrl+Shift+T)", state="normal")
            self.spatial_ts_copy_btn.configure(state="disabled")
            self.spatial_ts_open_btn.configure(state="disabled")

    def toggle_spatial_tailscale(self):
        self._sync_bridge_settings()
        cur = tailscale_serve_status(
            https_port=DEFAULT_TAILSCALE_HTTPS_PORT,
            target_port=self.spatial_bridge.port or DEFAULT_PORT,
        )
        target_enable = not bool(cur.get("active"))
        action_label = "Enabling" if target_enable else "Disabling"
        self.status.set(f"{action_label} Tailscale Remote (port {DEFAULT_TAILSCALE_HTTPS_PORT})...")
        self.window.update_idletasks()
        updated = set_tailscale_serve(
            enable=target_enable,
            https_port=DEFAULT_TAILSCALE_HTTPS_PORT,
            target_port=self.spatial_bridge.port or DEFAULT_PORT,
        )
        self.refresh_spatial_tailscale()
        if updated.get("active"):
            if updated.get("origin_added") and self.spatial_bridge.health(timeout=0.5) is not None:
                self.status.set(
                    f"Tailscale Remote ON: {updated.get('url')} (Restart Spatial Engine once to apply new origin)"
                )
            else:
                self.status.set(f"Tailscale Remote ON: {updated.get('url')}")
        else:
            self.status.set("Tailscale Remote OFF (loopback only).")

    def copy_spatial_tailscale_url(self):
        url = self.spatial_tailscale_state.get("url") or ""
        if not url:
            raise ValueError("Tailscale Remote URL is not active.")
        self.window.clipboard_clear()
        self.window.clipboard_append(url)
        self.status.set(f"Copied Tailscale URL: {url}")

    def open_spatial_tailscale_url(self):
        url = self.spatial_tailscale_state.get("url") or ""
        if not url:
            raise ValueError("Tailscale Remote URL is not active.")
        webbrowser.open(url)
        self.status.set(f"Opened {url} in browser.")

    def launch_spatial_project_room(self):
        self._sync_bridge_settings()
        cwd = self.spatial_cwd.get().strip()
        if not cwd:
            cwd, _ = self._resolve_active_project_cwd()
        if not cwd:
            raise ValueError("Choose a project or workspace directory first.")
        name = self.spatial_room_name.get().strip() or (self.project_id.get().strip() or "Agent Room")
        adapter = self.spatial_adapter.get().strip() or "shell"
        task = self.spatial_task.get().strip() or None
        if self.spatial_bridge.health(timeout=1.0) is None:
            self.start_spatial_engine()
        room = self.spatial_bridge.create_room(
            name=name,
            adapter=adapter,
            cwd=cwd,
            task=task,
            auto_start=True,
        )
        self.refresh_spatial()
        if room and room.get("roomId") and hasattr(self, "spatial_tree") and self.spatial_tree.exists(room["roomId"]):
            self.spatial_tree.selection_set(room["roomId"])
            self.update_spatial_selection_ui()
        self.status.set(f"Launched Spatial room '{name}' ({adapter}).")

    def _selected_spatial_room(self):
        sel = self.spatial_tree.selection()
        if not sel:
            raise ValueError("Select a room first.")
        room_id = sel[0]
        return next((r for r in self.spatial_rooms if r.get("roomId") == room_id), None)

    def spatial_room_action(self, action):
        self._sync_bridge_settings()
        room = self._selected_spatial_room()
        if not room:
            raise ValueError("Selected room is no longer present. Refresh.")
        rid = room["roomId"]
        if action == "start":
            self.spatial_bridge.start_room(rid)
            self.status.set(f"Started room {rid}.")
        elif action == "stop":
            self.spatial_bridge.stop_room(rid)
            self.status.set(f"Stopped room {rid}.")
        elif action == "restart":
            self.spatial_bridge.restart_room(rid)
            self.status.set(f"Restarted room {rid}.")
        elif action == "delete":
            if not messagebox.askyesno(
                "Delete room",
                f"Delete room '{room.get('name', rid)}'?",
                parent=self.window,
            ):
                return
            self.spatial_bridge.delete_room(rid)
            self.status.set(f"Deleted room {rid}.")
        self.refresh_spatial()

    def send_spatial_input(self):
        self._sync_bridge_settings()
        room = self._selected_spatial_room()
        if not room:
            raise ValueError("Select a running room first.")
        text = self.spatial_input.get()
        if not text:
            return
        self.spatial_bridge.send_input(room["roomId"], text + "\n")
        self.spatial_input.set("")
        self.status.set(f"Sent input to {room.get('name', room['roomId'])}.")

    def respond_spatial_prompt(self, response):
        self._sync_bridge_settings()
        room = self._selected_spatial_room()
        if not room or not room.get("pendingInput"):
            raise ValueError("Selected room has no pending approval prompt.")
        prompt = room["pendingInput"]
        options = prompt.get("options") or []
        chosen = response
        if options and response not in options:
            if response == "yes":
                chosen = next((o for o in options if o.lower() in ("y", "yes", "approve", "allow")), options[0])
            elif response == "no":
                chosen = next((o for o in options if o.lower() in ("n", "no", "deny", "reject")), options[-1])
        self.spatial_bridge.respond_prompt(
            room["roomId"],
            prompt["id"],
            chosen,
            run_id=room.get("runId"),
            expected_version=room.get("version"),
        )
        self.status.set(f"Sent manual response '{chosen}' to {room.get('name', room['roomId'])}.")
        self.refresh_spatial()

    def update_spatial_selection_ui(self):
        sel = self.spatial_tree.selection()
        room = next((r for r in self.spatial_rooms if sel and r.get("roomId") == sel[0]), None)
        pending = room.get("pendingInput") if room and room.get("status") == "WAITING_INPUT" else None
        if pending:
            opts = ", ".join(pending.get("options") or ["yes", "no"])
            self.spatial_prompt_text.set(
                f"[{room.get('name', room.get('roomId'))}] {pending.get('message', 'Approval requested')} (options: {opts})"
            )
            self.spatial_approve_btn.configure(state="normal")
            self.spatial_deny_btn.configure(state="normal")
        else:
            self.spatial_prompt_text.set("No pending approval prompt for the selected room.")
            self.spatial_approve_btn.configure(state="disabled")
            self.spatial_deny_btn.configure(state="disabled")

    def refresh_spatial(self, silent=False):
        try:
            self._sync_bridge_settings()
        except ValueError:
            if not silent:
                raise
            return
        if not silent:
            self.refresh_spatial_tailscale()
        st = self.spatial_bridge.status()
        if st["running"]:
            pid_part = f" · PID {st['pid']}" if st.get("pid") else ""
            self.spatial_badge.configure(text=f"Running · {st['url']}{pid_part}")
            try:
                self.spatial_rooms = self.spatial_bridge.list_rooms()
            except SpatialBridgeError:
                if not silent:
                    raise
                self.spatial_rooms = []
            self.render_spatial_rooms()
            self.schedule_spatial_polling()
        else:
            self.spatial_badge.configure(text=f"Stopped · {st['url']}")
            self.spatial_rooms = []
            self.render_spatial_rooms()
            self.stop_spatial_polling()

    def render_spatial_rooms(self):
        if hasattr(self, "spatial_rooms_summary"):
            total = len(self.spatial_rooms)
            working = sum(1 for r in self.spatial_rooms if r.get("status") == "WORKING")
            waiting = sum(1 for r in self.spatial_rooms if r.get("status") == "WAITING_INPUT")
            self.spatial_rooms_summary.configure(
                text=(
                    f"Active Rooms: {total} · Working: {working} · Waiting: {waiting}  "
                    "· Open Isometric Office to manage multi-floor rooms, terminals & approvals."
                )
            )
        if not hasattr(self, "spatial_tree"):
            return
        prev = self.spatial_tree.selection()
        self.spatial_tree.delete(*self.spatial_tree.get_children())
        for room in self.spatial_rooms:
            rid = room.get("roomId", "")
            proc = room.get("process") or {}
            task = room.get("task") or {}
            self.spatial_tree.insert(
                "",
                "end",
                iid=rid,
                values=(
                    room.get("name", rid),
                    room.get("adapter", ""),
                    room.get("status", ""),
                    proc.get("pid") if proc.get("pid") is not None else "—",
                    task.get("name") or "—",
                    room.get("cwd") or "—",
                ),
            )
        if prev and self.spatial_tree.exists(prev[0]):
            self.spatial_tree.selection_set(prev[0])
        self.update_spatial_selection_ui()

    def schedule_spatial_polling(self):
        self.stop_spatial_polling()
        if not self.window.winfo_exists():
            return
        try:
            if self.tabs.index(self.tabs.select()) != self.spatial_tab_index:
                return
        except tk.TclError:
            return
        self.spatial_poll_job = self.window.after(6000, self._poll_spatial_tick)

    def stop_spatial_polling(self):
        if self.spatial_poll_job is not None:
            try:
                self.window.after_cancel(self.spatial_poll_job)
            except tk.TclError:
                pass
            self.spatial_poll_job = None

    def _poll_spatial_tick(self):
        self.spatial_poll_job = None
        if not self.window.winfo_exists():
            return
        try:
            if self.tabs.index(self.tabs.select()) != self.spatial_tab_index:
                return
            if not self.window.winfo_viewable():
                self.spatial_poll_job = self.window.after(6000, self._poll_spatial_tick)
                return
        except tk.TclError:
            return
        self.refresh_spatial(silent=True)

    def on_close(self):
        self.stop_spatial_polling()
        owned_alive = self.spatial_bridge._owned and (
            (self.spatial_bridge._process is not None and self.spatial_bridge._process.poll() is None)
            or self.spatial_bridge.health(timeout=0.5) is not None
        )
        if owned_alive:
            if messagebox.askyesno(
                "Spatial Engine",
                "Spatial Engine was started by AgentSpace Desktop. Stop it before exiting?",
                parent=self.window,
            ):
                try:
                    self.spatial_bridge.stop_engine()
                except Exception:
                    self.spatial_bridge._close_log_handle()
            else:
                self.spatial_bridge._close_log_handle()
        else:
            self.spatial_bridge._close_log_handle()
        self.window.destroy()

    def reload_features(self):
        self.feature_info = None
        self.feature_key = None
        self.render_features()
        pid = self.project_id.get().strip()
        if not pid or not self.loaded_root:
            self.map_status.configure(text="Select a project first.")
            return
        root = self.active_root()
        info = load_feature_map(root, pid)
        self.feature_key = (root, pid)
        self.feature_info = info
        errors, warnings = check_feature_map(root, pid, info)
        self.map_status.configure(text=f"{pid}: " + ("; ".join(errors + warnings) if errors or warnings
                                   else "Map session and paths agree. Symbols and source facts are not checked."))
        self.render_features()

    def render_features(self):
        self.feature_rows = find_features(self.feature_info, self.feature_query.get())
        self.feature_list.delete(0, "end")
        self.show_text(self.feature_detail, "")
        for row in self.feature_rows:
            self.feature_list.insert("end", f"{row['id']} — {row['name']}")

    def show_feature(self):
        selected = self.feature_list.curselection()
        if not selected:
            return
        row = self.feature_rows[selected[0]]
        routes = feature_routes(self.feature_info, row["id"])
        self.show_text(self.feature_detail, "\n\n".join(
            r["name"] + " [" + r["status"] + "]\n" + "\n".join(r["sources"]) for r in routes))

    def copy_feature(self):
        selected = self.feature_list.curselection()
        if not selected or self.feature_key != (self.active_root(), self.project_id.get().strip()):
            raise ValueError("Reload the map and select a feature.")
        prompt = make_feature_prompt(self.active_root(), self.project_id.get().strip(),
                                     self.feature_rows[selected[0]]["id"])
        self.window.clipboard_clear()
        self.window.clipboard_append(prompt)
        self.status.set("Focused read-only prompt copied.")

    def build_connections(self, page):
        ttk.Label(page, text="AI connections", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page, text="AgentSpace generates prompts locally. DevSpace or another authorized file tool provides access.",
                  style="Muted.TLabel", wraplength=690).pack(anchor="w", pady=(8, 18))
        for name, url in AI_LINKS.items():
            if name == "Other / local":
                continue
            row = ttk.Frame(page, padding=(0, 6))
            row.pack(fill="x")
            ttk.Label(row, text=name, width=22).pack(side="left")
            if url:
                self.button(row, "Open AI", lambda link=url: webbrowser.open(link), side="left")
            else:
                ttk.Label(row, text="Local CLI: run it inside your workspace folder",
                          style="Muted.TLabel").pack(side="left")
        self.button(page, "Open DevSpace GUI", self.open_devspace_gui, True, anchor="w", pady=6)
        self.button(page, "DevSpace setup guide",
                    lambda: webbrowser.open("https://github.com/guwoh/agentspace/blob/main/docs/DEVSPACE.md"), anchor="w", pady=10)
        self.button(page, "Gemini CLI / agy guide",
                    lambda: webbrowser.open("https://github.com/guwoh/agentspace/blob/main/docs/LOCAL_CLI.md"), anchor="w")
        self.button(page, "Check local DevSpace command", self.devspace_check, anchor="w")
        ttk.Label(page, text="A detected executable is not proof of an active MCP connection.\n"
                  "Connect and authenticate in your AI client; never paste credentials into prompts.",
                  style="Muted.TLabel", wraplength=690).pack(anchor="w", pady=12)

    def build_backup(self, page):
        ttk.Label(page, text="Backup and settings", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page, text="Backups contain private Markdown context, protocol, skills and prompt files. "
                  "They are not encrypted and do not include project source or raw datasets.",
                  style="Muted.TLabel", wraplength=670).pack(anchor="w", pady=12)
        self.button(page, "Create private ZIP backup", self.create_backup, True, anchor="w", pady=4)
        self.button(page, "Restore into new folder", self.restore_backup, anchor="w", pady=4)
        ttk.Separator(page).pack(fill="x", pady=18)
        ttk.Label(page, text="Interface scale", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page, text="Uses OS scaling at startup. Adjust text with Ctrl + / − or Ctrl + 0 to reset. Per-monitor scaling is not guaranteed.",
                  style="Muted.TLabel", wraplength=620).pack(anchor="w", pady=8)
        scale = ttk.Frame(page)
        scale.pack(anchor="w")
        for size in (9, 10, 12, 14, 16):
            self.button(scale, str(size), lambda n=size: self.set_font(n), side="left", padx=3)
        ttk.Label(page, text=f"AgentSpace {VERSION} · Local files · MIT",
                  style="Muted.TLabel").pack(anchor="w", pady=20)

    def change_font(self, delta):
        self.set_font(max(8, min(18, self.font_size + delta)))
        return "break"

    def set_font(self, size):
        self.font_size = size
        self.body_font.configure(size=size)
        self.mono_font.configure(size=size)
        style = ttk.Style(self.window)
        self.heading_font.configure(size=size + 7)
        self.bold_font.configure(size=size)
        style.configure(".", font=self.body_font)
        style.configure("Treeview", rowheight=max(26, int(self.body_font.metrics("linespace") * 1.7)))
        for w_name in ("history", "skill_list", "feature_list"):
            if hasattr(self, w_name):
                getattr(self, w_name).configure(font=self.body_font)
        if hasattr(self, "devspace_panel") and hasattr(self.devspace_panel, "list"):
            self.devspace_panel.list.configure(font=self.body_font)
        self.status.set(f"Interface font size: {size} pt")
        self.window.update_idletasks()
        for canvas, page, handle in self.page_views:
            self.fit_page(canvas, page, handle)

    def toggle_demo(self):
        if self.demo_active:
            self.root.set(self.return_root)
            self.demo_active = False
            self.demo_button.configure(text="Try demo")
            if self.return_root:
                self.refresh()
            else:
                self.loaded_root = None
                self.projects = []
                self.tree.delete(*self.tree.get_children())
                self.search.set("")
                self.project_count.configure(text="")
                self.project_id.set("")
                self.project_combo.configure(values=[])
                self.skill_names = []
                if hasattr(self, "skill_list"):
                    self.skill_list.delete(0, "end")
                self.loaded_skill = None
                if hasattr(self, "skill_editor"):
                    self.show_text(self.skill_editor, "", readonly=False)
                if hasattr(self, "skill_title"):
                    self.skill_title.configure(text="No skill open.")
                self.refresh_history()
                self.show_text(self.prompt_text, "")
                self.calendar_rows=[]
                self.calendar_day=None
                self.render_calendar()
                self.summary.configure(text="No workspace loaded.")
                self.guide.configure(text="Choose a private workspace, or try the fictional demo.")
            self.status.set("Exited demo. Your private workspace was not changed.")
            return
        if self.demo_dir is None:
            self.demo_dir = tempfile.TemporaryDirectory(prefix="agentspace-demo-")
            try:
                self.demo_root = create_demo(Path(self.demo_dir.name) / "workspace")
            except Exception:
                self.demo_dir.cleanup()
                self.demo_dir = None
                raise
        self.return_root = str(self.loaded_root) if self.loaded_root is not None else ""
        self.root.set(str(self.demo_root))
        self.demo_active = True
        self.demo_button.configure(text="Exit demo")
        self.refresh()
        self.tree.selection_set("demo-robot")
        self.select_project()
        self.mode.set("Resume")
        self.tabs.select(2)
        self.status.set("Fictional demo. No AI connection needed; no private files changed.")

    def browse(self):
        chosen = filedialog.askdirectory(parent=self.window)
        if chosen:
            self.root.set(chosen)
            self.refresh()

    def browse_new_root(self):
        chosen = filedialog.askdirectory(parent=self.window)
        if chosen:
            self.new_root.set(chosen)

    def open_workspace(self):
        open_folder(root_path(self.root.get()))

    def init_workspace(self):
        chosen = self.root.get().strip()
        if not chosen:
            raise ValueError("Enter a private workspace path first.")
        if not messagebox.askyesno("Initialize", "Create missing starter files at this path? Existing files are preserved.",
                                   parent=self.window):
            return
        count, skipped = initialize(chosen)
        self.refresh()
        self.status.set(f"Initialized: {count} created, {skipped} existing files preserved.")

    def active_root(self):
        root = root_path(self.root.get())
        if self.loaded_root != root:
            raise ValueError("Workspace path changed. Click Refresh before using project actions.")
        return root

    def refresh(self):
        if not self.root.get().strip():
            raise ValueError("Choose a private workspace.")
        root = root_path(self.root.get())
        self.projects = registry(root)
        changed_workspace = self.loaded_root != root
        if self.demo_active and root != self.demo_root:
            self.demo_active = False
            self.demo_button.configure(text="Try demo")
        self.loaded_root = root
        if changed_workspace:
            self.project_id.set("")
            self.clear_task()
            self.new_root.set("")
            self.mode.set("Resume")
        self.guide.configure(text=("DEMO • Fictional robot project. Try Start project, Generate & copy, and context check. "
                                   "No AI connection needed for this preview." if self.demo_active else
                                   "Select a project and click Start project. Copy the prompt into an authorized AI session."))
        if changed_workspace:
            self.show_unregistered.set(False)
            self.search.set("")
        self.render_projects()
        self.summary.configure(text=f"{sum(p['registered'] for p in self.projects)} registered projects · {root}")
        previous_skills = [] if changed_workspace else self.selected_skills()
        self.skill_names = skills(root)
        if hasattr(self, "skill_list"):
            self.skill_list.delete(0, "end")
            for i, name in enumerate(self.skill_names):
                self.skill_list.insert("end", name)
                if name in previous_skills:
                    self.skill_list.selection_set(i)
        # Never carry an editor buffer into a different workspace.
        self.loaded_skill = None
        if hasattr(self, "skill_editor"):
            self.show_text(self.skill_editor, "", readonly=False)
        if hasattr(self, "skill_title"):
            self.skill_title.configure(text="No skill open.")
        if self.project_id.get() in self.tree.get_children():
            self.tree.selection_set(self.project_id.get())
        else:
            self.project_id.set("")
        self.refresh_history()
        self.show_text(self.prompt_text, "")
        self.calendar_day=None
        self.refresh_calendar()
        self.sync_spatial_project()
        self.status.set("Workspace refreshed. No context was changed.")

    def focus_search(self):
        self.tabs.select(2)
        self.search_entry.focus_set()
        return "break"

    def render_projects(self):
        visible = filter_projects(self.projects, self.search.get(), self.show_unregistered.get())
        # Preserve a selected row if it remains visible. Never silently select another.
        previous = self.tree.selection()
        selected_id = self.project_id.get()
        self.tree.delete(*self.tree.get_children())
        for item in visible:
            self.tree.insert("", "end", iid=item["id"], text=item["id"],
                             values=(item["name"], item["session"],
                                     "Registered" if item["registered"] else "Folder only"))
        allowed = filter_projects(self.projects, "", self.show_unregistered.get())
        self.project_combo.configure(values=[p["id"] for p in allowed])
        self.project_count.configure(text=f"{len(visible)} shown · {len(self.projects) - sum(p['registered'] for p in self.projects)} folder-only")
        if previous and previous[0] == selected_id and selected_id in self.tree.get_children():
            self.tree.selection_set(selected_id)
        elif previous and previous[0] == selected_id:
            self.project_id.set("")
            self.refresh_history()
            self.show_text(self.prompt_text, "")

    def quick_resume(self):
        self.active_root()
        selected = self.tree.selection()
        if not selected:
            raise ValueError("Select a visible project first.")
        self.project_id.set(selected[0])
        self.mode.set("Resume")
        self.copy_prompt()
        self.tabs.select(2)

    def choose_prompt_project(self):
        pid = self.project_id.get().strip()
        if pid in self.tree.get_children():
            self.tree.selection_set(pid)
        else:
            self.tree.selection_remove(*self.tree.selection())
        if self.mode.get() == "New project":
            self.mode.set("Resume")
        self.refresh_history()
        if self.mode.get() != "Compile task":
            self.generate()

    def select_project(self):
        chosen = self.tree.selection()
        if chosen and chosen[0] != self.project_id.get():
            self.project_id.set(chosen[0])
            self.mode.set("Resume")
            self.show_text(self.prompt_text, "")
            self.refresh_history()

    def refresh_history(self):
        if not hasattr(self, "history"):
            return
        self.history.delete(0, "end")
        self.files = project_files(self.active_root(), self.project_id.get()) if self.project_id.get() else []
        for rel in self.files:
            self.history.insert("end", rel.split("/", 2)[-1])
        if hasattr(self, "context_text"):
            self.show_text(self.context_text, "")
        if self.files:
            self.history.selection_set(0)
            self.view_history()

    def view_history(self):
        if not hasattr(self, "history"):
            return
        chosen = self.history.curselection()
        if chosen and hasattr(self, "context_text"):
            self.show_text(self.context_text, read_text(self.active_root(), self.files[chosen[0]]))

    def selected_skills(self):
        if not hasattr(self, "skill_list"):
            return []
        return [self.skill_names[i] for i in self.skill_list.curselection()
                if i < len(self.skill_names)]

    def switch_prompt(self, mode):
        self.mode.set(mode)
        self.tabs.select(2)
        if not self.project_id.get():
            self.status.set("Choose a project, or use New project to begin.")
            return
        self.generate()

    def new_project(self):
        pid = simpledialog.askstring("New project", "Project ID (lowercase, hyphens):", parent=self.window)
        if not pid:
            return
        if any(p["id"] == pid for p in self.projects):
            raise ValueError("Project ID already exists. Select it and use Start project.")
        self.project_id.set(pid)
        self.new_root.set("")
        self.mode.set("New project")
        self.tabs.select(2)
        self.show_text(self.prompt_text, "")
        self.status.set("Enter the project root and generate a prompt. Registration happens on first explicit save.")

    def invalidate_prompt(self):
        self.show_text(self.prompt_text, "")

    def on_task_modified(self, event=None):
        if self.task_text.edit_modified():
            self.task_text.edit_modified(False)
            self.invalidate_prompt()

    def on_task_project_changed(self):
        pid = self.project_id.get()
        if pid != self.task_project:
            self.task_project = pid
            self.clear_task()
        self.sync_spatial_project()

    def clear_task(self):
        self.task_text.delete("1.0", "end")
        self.task_text.edit_modified(False)
        self.task_feature.set("")
        self.task_mode.set("Analysis")
        self.task_tests.set(True)
        self.show_text(self.prompt_text, "")

    def generate(self):
        self.invalidate_prompt()
        self.task_text.edit_modified(False)
        if self.mode.get() == "Compile task":
            result = compile_task(self.active_root(), self.project_id.get().strip(),
                                  self.task_text.get("1.0", "end-1c"), self.provider.get(),
                                  self.task_mode.get(), self.selected_skills(),
                                  self.task_feature.get(), self.task_tests.get())
        else:
            result = make_prompt(self.active_root(), self.project_id.get().strip(), self.mode.get(),
                                 self.selected_skills(), self.new_root.get())
        self.show_text(self.prompt_text, result)
        self.status.set("Demo prompt only. No AI request sent." if self.demo_active else "Prompt generated locally. No AI request sent.")
        return result

    def copy_prompt(self):
        result = self.generate()
        self.window.clipboard_clear()
        self.window.clipboard_append(result)
        self.status.set("Fictional demo prompt copied. No AI connection needed to try the app." if self.demo_active else "Prompt copied. Paste into your authorized AI session.")

    def open_ai(self):
        url = AI_LINKS[self.provider.get()]
        if not url:
            self.status.set("Local client: start it inside your workspace folder and paste the prompt.")
        else:
            webbrowser.open(url)

    def check_context(self):
        errors, warnings = verify(self.active_root(), self.project_id.get())
        detail = "\n".join(["FAIL: " + e for e in errors] + ["WARN: " + w for w in warnings])
        if errors:
            messagebox.showwarning("Context check", detail, parent=self.window)
        else:
            messagebox.showinfo("Context check", "Saved files agree structurally.\n" + detail, parent=self.window)
        self.status.set("Context check complete; no files modified.")

    def load_skill(self):
        chosen = self.selected_skills()
        if len(chosen) != 1:
            raise ValueError("Select exactly one skill to edit.")
        name = chosen[0]
        content = read_text(self.active_root(), f"skills/{name}/SKILL.md")
        self.loaded_skill = (name, content, root_path(self.root.get()))
        self.show_text(self.skill_editor, content, readonly=False)
        self.skill_title.configure(text=f"Editing {name}")

    def new_skill(self):
        name = simpledialog.askstring("New skill", "Skill ID (lowercase, hyphens):", parent=self.window)
        if name:
            self.loaded_skill = (name, None, root_path(self.root.get()))
            self.show_text(self.skill_editor, f"# {name}\n\nDescribe when and how to use this skill.\n", readonly=False)
            self.skill_title.configure(text=f"New skill: {name}")

    def write_skill(self):
        if self.loaded_skill is None:
            raise ValueError("Open or create a skill first.")
        name, previous, loaded_root = self.loaded_skill
        if root_path(self.root.get()) != loaded_root:
            raise ValueError("Workspace changed; reopen the skill.")
        content = self.skill_editor.get("1.0", "end-1c")
        if not messagebox.askyesno("Save skill", f"Write skill {name} to your private workspace?",
                                   parent=self.window):
            return
        save_skill(loaded_root, name, content, previous)
        self.refresh()
        self.status.set(f"Saved skill: {name}")

    def create_backup(self):
        target = filedialog.asksaveasfilename(parent=self.window, defaultextension=".zip",
                                              filetypes=[("ZIP backup", "*.zip")])
        if target and messagebox.askyesno("Private backup",
                                          "Create an unencrypted archive of private context? Keep it confidential.",
                                          parent=self.window):
            count = backup(self.active_root(), target)
            self.status.set(f"Private backup created: {count} files.")

    def restore_backup(self):
        source = filedialog.askopenfilename(parent=self.window, filetypes=[("ZIP backup", "*.zip")])
        if not source:
            return
        parent = filedialog.askdirectory(parent=self.window, title="Choose parent folder for restored workspace")
        if not parent:
            return
        name = simpledialog.askstring("Restore", "New folder name:", parent=self.window)
        if not name:
            return
        if name in (".", "..") or any(c in name for c in ("/", "\\", ":")):
            raise ValueError("Enter a single folder name.")
        dest = Path(parent) / name
        count = restore(source, dest)
        self.root.set(str(dest))
        self.refresh()
        self.status.set(f"Restored {count} files. Review project root paths before reuse.")

    def open_devspace_gui(self):
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--devspace-gui"]
        else:
            command = [sys.executable, "-B", str(Path(__file__).with_name("devspace_gui.py"))]
        subprocess.Popen(command)
        self.status.set("DevSpace configuration GUI opened separately. No connection or settings changed automatically.")

    def devspace_check(self):
        path = shutil.which("devspace")
        messagebox.showinfo("DevSpace", "Executable found: " + path if path else
                            "DevSpace not found in this process's PATH.", parent=self.window)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--devspace-gui":
        from devspace_gui import main as devspace_main
        return devspace_main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="")
    parser.add_argument("--smoke-test", action="store_true", help="create and destroy the GUI")
    args = parser.parse_args()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass
    try:
        window = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open desktop display: {exc}", file=sys.stderr)
        return 1
    if args.smoke_test:
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            initialize(root)
            app = Desktop(window, str(root))
            assert app.tabs.index("end") == 5
            assert app.spatial_adapter.get() == "agy-work"
            assert hasattr(app, "devspace_panel")
            app.tabs.select(2)
            app.project_id.set("demo-site")
            assert "demo-site" in app.generate()
            app.copy_prompt()
            assert "demo-site" in window.clipboard_get()
            app.toggle_demo()
            assert app.demo_active and app.project_id.get() == "demo-robot"
            assert verify(app.active_root(), "demo-robot") == ([], [])
            app.quick_resume()
            assert "demo-robot" in window.clipboard_get()
            app.mode.set("Compile task")
            app.provider.set("Codex")
            app.task_mode.set("Implementation")
            app.task_feature.set("driver")
            app.task_text.insert("1.0", "Inspect fictional motor driver")
            window.update()
            compiled = app.generate()
            assert "Target AI: Codex" in compiled and "Inspect fictional motor driver" in compiled
            assert "Run relevant permitted tests" in compiled
            app.copy_prompt()
            assert window.clipboard_get() == compiled
            app.provider.set("Claude")
            assert not app.prompt_text.get("1.0", "end-1c").strip()
            assert "Target AI: Claude" in app.generate()
            app.task_text.insert("end", " again")
            window.update()
            assert not app.prompt_text.get("1.0", "end-1c").strip()
            app.project_id.set("another-fictional-project")
            assert not app.task_text.get("1.0", "end-1c").strip()
            assert not app.task_feature.get() and app.task_mode.get() == "Analysis"
            app.project_id.set("demo-robot")
            try:
                app.generate()
            except ValueError:
                pass
            else:
                raise AssertionError("Blank task must be rejected")
            app.tabs.select(2)
            app.search.set("missing")
            window.update()
            assert not app.tree.get_children()
            assert not app.project_id.get()
            app.search.set("ROBOT")
            assert app.tree.get_children() == ("demo-robot",)
            app.tree.selection_set("demo-robot")
            app.select_project()
            app.quick_resume()
            assert "demo-robot" in window.clipboard_get()
            window.geometry("920x600")
            for size in (10, 12, 16):
                app.set_font(size)
                for index in (0, 1, 2, 3, 4):
                    app.tabs.select(index)
                    window.update()
                    if index in app.page_views:
                        canvas, page, handle = app.page_views[index]
                        assert canvas.winfo_width() > 10 and canvas.winfo_height() > 10
                        assert int(float(canvas.itemcget(handle, "height"))) >= page.winfo_reqheight()
                        assert int(float(canvas.itemcget(handle, "width"))) >= page.winfo_reqwidth()
                assert app.tree.winfo_width() > 10 and app.prompt_text.winfo_height() > 10
            app.set_font(10)
            app.tabs.select(3)
            original_notes="First line\n"+"\n".join(f"• Long note {i}" for i in range(40))
            event = save_calendar_event(app.active_root(),"Fictional appointment","2030-01-03",project="demo-robot",notes=original_notes)
            app.calendar_month=date(2030,1,1)
            app.refresh_calendar()
            window.update()
            assert app.calendar_tree.get_children() == (event["id"],)
            assert app.calendar_notes.get("1.0","end-1c")==original_notes
            assert str(app.calendar_notes.cget("state"))=="disabled"
            assert app.calendar_notes.tag_ranges("bullet")
            app.calendar_notes.event_generate("<Button-5>")
            window.update()
            assert app.calendar_notes.yview()[0]>0
            app.calendar_notes.event_generate("<Button-4>")
            window.update()
            assert app.calendar_notes.yview()[0]==0
            app.calendar_canvas.yview_moveto(0)
            app.calendar_notes.yview_moveto(1)
            app.calendar_notes.event_generate("<Button-5>")
            window.update()
            assert app.calendar_canvas.yview()[0]>0
            app.calendar_canvas.yview_moveto(0)
            next(w for w in app.calendar_grid.winfo_children() if isinstance(w,ttk.Button)).event_generate("<Button-5>")
            window.update()
            assert app.calendar_canvas.yview()[0]>0
            app.select_calendar_day("2030-01-04")
            assert not app.calendar_tree.get_children()
            assert not app.calendar_notes.get("1.0","end-1c")
            app.select_calendar_day("2030-01-03")
            assert app.calendar_notes.get("1.0","end-1c")==original_notes
            app.calendar_tree.selection_set(event["id"])
            app.refresh_calendar()
            assert app.calendar_tree.selection()==(event["id"],)
            app.edit_calendar(event)
            editor=next(w for w in window.winfo_children() if isinstance(w,tk.Toplevel))
            form=editor.winfo_children()[0]
            notes_frame=next(w for w in form.winfo_children() if isinstance(w,ttk.Frame))
            notes=next(w for w in notes_frame.winfo_children() if isinstance(w,tk.Text))
            assert editor.winfo_viewable() and editor.grab_current()==editor
            assert notes.get("1.0","end-1c")==original_notes
            notes.event_generate("<Button-5>")
            window.update()
            assert notes.yview()[0]>0
            notes.insert("end","\nEdited")
            next(w for w in form.winfo_children() if isinstance(w,ttk.Button) and w.cget("text")=="Save").invoke()
            assert calendar_events(app.active_root())[0]["notes"]==original_notes+"\nEdited"
            assert app.calendar_notes.get("1.0","end-1c")==original_notes+"\nEdited"
            app.calendar_status("done")
            assert calendar_events(app.active_root())[0]["status"]=="done"
            app.toggle_demo()
            assert app.active_root() == root
            assert not app.calendar_tree.get_children()
            assert not (root/"calendar.json").exists()
            assert not app.selected_skills()
            app.demo_dir.cleanup()
            window.update_idletasks()
            window.update()
            window.destroy()
        return 0
    app = Desktop(window, args.workspace)
    try:
        window.mainloop()
    finally:
        if app.demo_dir is not None:
            app.demo_dir.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
