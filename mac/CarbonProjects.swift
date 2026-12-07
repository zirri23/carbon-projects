import SwiftUI
import AppKit

struct Project: Codable, Identifiable {
    var id: String
    var name: String
    var roots: [String]
    var profile: SourceProfile?
}
struct Chat: Codable, Identifiable { var id: String; var project: String; var title: String; var mode: Int }
struct Catalog: Codable { let projects: [Project]; let chats: [Chat] }
struct SourceProfile: Codable {
    var repo: String
    var base: String
    var read: [String]
    var write: [String]
    var create: [String]?
    var test: [String]?
}
struct Failure: LocalizedError { var message: String; var errorDescription: String? { message } }

enum Backend {
    static func request(_ operation: String, _ payload: [String: Any] = [:]) async throws -> Data {
        let input = try JSONSerialization.data(withJSONObject: payload)
        return try await Task.detached(priority: .userInitiated) {
            let proc = Process()
            let environment = ProcessInfo.processInfo.environment
            let support = environment["CARBON_PROJECTS_SUPPORT"].map { URL(fileURLWithPath: $0) }
                ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Carbon Projects")
            let data = try Data(contentsOf: support.appendingPathComponent("site.json"))
            guard let site = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let python = site["python"] as? String else {
                throw Failure(message: "Run setup before opening Carbon Projects.")
            }
            proc.executableURL = URL(fileURLWithPath: python)
            let root = Bundle.main.resourceURL!.appendingPathComponent("host")
            proc.arguments = ["-E", "-s", "-B", root.appendingPathComponent("stock.py").path, operation]
            let out = Pipe(), into = Pipe()
            proc.standardOutput = out
            proc.standardError = FileHandle.nullDevice
            proc.standardInput = into
            try proc.run()
            try into.fileHandleForWriting.write(contentsOf: input)
            try into.fileHandleForWriting.close()
            let isReadOnly = ["catalog", "standard-list"].contains(operation)
            let timeout = DispatchWorkItem { if proc.isRunning { proc.terminate() } }
            if isReadOnly { DispatchQueue.global().asyncAfter(deadline: .now() + 20, execute: timeout) }
            defer { timeout.cancel() }
            let result = out.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            if isReadOnly && proc.terminationReason == .uncaughtSignal {
                throw Failure(message: "Access is taking longer than expected. Check for a macOS Files and Folders permission request, then click Refresh.")
            }
            if proc.terminationStatus != 0 {
                let message = (try? JSONSerialization.jsonObject(with: result)) as? [String:String]
                throw Failure(message: message?["error"] ?? "Could not contact the local Carbon service.")
            }
            return result
        }.value
    }
}

@MainActor
struct Content: View {
    @State private var projects: [Project] = []
    @State private var chats: [Chat] = []
    @State private var projectID = ""
    @State private var chatID: String?
    @State private var root = ""
    @State private var title = ""
    @State private var brief = false
    @State private var busy = false
    @State private var message = ""
    @State private var status = ""
    @State private var showLauncher = false
    @State private var loadedCatalog = false
    @State private var showScope = false
    @State private var confirmRevoke = false
    @State private var standardMode = false
    @State private var defaultConfirm = false
    @State private var restoreConfirm = false
    @State private var edit = SourceProfile(repo: "", base: "", read: [], write: [], create: [], test: nil)
    var project: Project? { projects.first { $0.id == projectID } }
    var visibleChats: [Chat] { chats.filter { $0.project == projectID } }

    func load() async throws {
        let all = try JSONDecoder().decode(Catalog.self, from: await Backend.request("catalog"))
        loadedCatalog = true
        projects = all.projects
        chats = all.chats
        if !projects.contains(where: { $0.id == projectID }) { projectID = projects.first?.id ?? "" }
        if root.isEmpty || project?.roots.contains(root) != true { root = project?.roots.first ?? "" }
    }
    func perform(_ work: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        busy = true
        message = ""
        Task {
            do { try await work() } catch { message = error.localizedDescription }
            busy = false
        }
    }
    func openChat(_ operation: String, _ payload: [String:Any]) async throws {
        let data = try await Backend.request(operation, payload)
        guard let object = try JSONSerialization.jsonObject(with: data) as? [String:String],
              let url = URL(string: object["url"] ?? ""), url.scheme == "codex", url.host == "threads",
              let id = UUID(uuidString: String(url.path.dropFirst())),
              id.uuidString.lowercased() == object["thread"],
              NSWorkspace.shared.open(url) else {
            throw Failure(message:"Codex could not open this chat. It remains in this project's list.")
        }
        chatID = object["thread"]
        title = ""
        try await load()
    }
    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 12) {
                Button("Standard Codex") { standardMode = true }
                Divider()
                Text("Saved projects").font(.headline)
                List(projects, selection: $projectID) { item in Text(item.name).tag(item.id) }
                    .listStyle(.sidebar)
                Button("Refresh") { perform { try await load() } }.disabled(busy)
                Menu("New Chat default") {
                    Button("Use Carbon for New Chat…") { defaultConfirm = true }
                    Button("Restore previous default…") { restoreConfirm = true }
                }
            }.padding().frame(minWidth: 165, idealWidth: 195, maxWidth: 225)
            Divider()
            VStack(alignment: .leading, spacing: 13) {
                Text(project?.name ?? "Carbon Projects").font(.title2.bold())
                Text("In Codex, select a saved project and choose New Chat.").foregroundStyle(.secondary)
                Text("Gemini 4 Carbon High").font(.caption)
                if let project {
                    if project.roots.count > 1 {
                        Picker("Working folder", selection: $root) {
                            ForEach(project.roots, id: \.self) { path in Text(path).tag(path) }
                        }
                    }
                    DisclosureGroup("Start a chat from this helper", isExpanded: $showLauncher) {
                        VStack(alignment: .leading, spacing: 8) {
                            TextField("Chat title (optional)", text: $title).textFieldStyle(.roundedBorder)
                            Button("Start in Codex") { perform {
                                try await openChat("new", ["project":project.id,"root":root,"title":title,"brief":brief])
                            } }.buttonStyle(.borderedProminent)
                            Toggle("Limit this chat to my prompt", isOn: $brief)
                        }.padding(.top, 4)
                    }
                    Button(project.profile == nil ? "Optional file scope…" : "Edit optional file scope…") {
                        edit = project.profile ?? SourceProfile(repo: root, base: root, read: [], write: [], create: [], test: nil)
                        showScope = true
                    }
                    if !visibleChats.isEmpty {
                        Divider()
                        List(visibleChats, selection: $chatID) { chat in Text(chat.title).tag(chat.id) }
                        HStack {
                            Button("Open in Codex") { if let id = chatID { perform { try await openChat("open", ["thread":id]) } } }
                                .disabled(chatID == nil)
                            Button("Run details") {
                                if let id = chatID { perform {
                                    let data = try await Backend.request("status", ["thread":id])
                                    status = (try JSONSerialization.jsonObject(with:data) as? [String:String])?["status"] ?? ""
                                } }
                            }.disabled(chatID == nil)
                            Button("Stop Carbon…") { confirmRevoke = true }.disabled(chatID == nil)
                        }
                    } else { Spacer() }
                    if !status.isEmpty { Text(status).textSelection(.enabled).font(.caption.monospaced()) }
                } else {
                    if busy { Text("Loading saved projects…").foregroundStyle(.secondary) }
                    else if loadedCatalog && message.isEmpty { Text("Add a local project in Codex to get started.").foregroundStyle(.secondary) }
                    Spacer()
                }
                if busy { ProgressView().controlSize(.small) }
                if !message.isEmpty { Text(message).foregroundStyle(.red).textSelection(.enabled) }
            }.padding(22).frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
        }
        .frame(minWidth: 660, minHeight: 435)
        .task { perform { try await load() } }
        .onChange(of: projectID) { _,_ in root = project?.roots.first ?? ""; chatID = nil; status = ""; message = ""; brief = false }
        .onChange(of: chatID) { _,_ in status = "" }
        .onOpenURL { url in
            guard url.scheme == "carbonprojects", (url.path.isEmpty || url.path == "/"), url.query == nil else { return }
            if url.host == "standard" { standardMode = true }
            if url.host == "scope" {
                perform {
                    try await load()
                    if let p=project {
                        edit=p.profile ?? SourceProfile(repo:root,base:root,read:[],write:[],create:[],test:nil)
                        showScope=true
                    }
                }
            }
        }
        .sheet(isPresented:$standardMode) { StandardPane(projects:projects) }
        .confirmationDialog("Use Carbon for stock New Chat?",isPresented:$defaultConfirm) {
            Button("Use Carbon") { perform {
                let r=try await Backend.request("default-enable")
                status=(try JSONSerialization.jsonObject(with:r) as? [String:String])?["status"] ?? ""
            } }
            Button("Cancel",role:.cancel) { }
        } message: {
            Text("This changes the default on this Mac. Saved local projects use Carbon. A new projectless chat needs Standard Codex. Older OpenAI chats remain available there.")
        }
        .confirmationDialog("Restore the previous model and provider?",isPresented:$restoreConfirm) {
            Button("Restore") { perform {
                let r=try await Backend.request("default-restore")
                status=(try JSONSerialization.jsonObject(with:r) as? [String:String])?["status"] ?? ""
            } }
            Button("Cancel",role:.cancel) { }
        }
        .confirmationDialog("Stop Carbon for this chat?", isPresented:$confirmRevoke) {
            Button("Stop Carbon",role:.destructive) { if let id=chatID { perform {
                _ = try await Backend.request("revoke",["thread":id]); try await load()
                message = "Carbon access has ended. Your chat history is still available."
            } } }
            Button("Cancel",role:.cancel) { }
        }
        .sheet(isPresented:$showScope) { ScopeForm(profile:edit) { updated in
            showScope = false
            perform {
                let profileObject: Any
                if let updated { profileObject = try JSONSerialization.jsonObject(with:JSONEncoder().encode(updated)) }
                else { profileObject = NSNull() }
                _ = try await Backend.request("profile",["project":projectID,"profile":profileObject])
                try await load()
            }
        } }
    }
}

struct ScopeForm: View {
    var profile: SourceProfile
    let save: (SourceProfile?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var repo: String
    @State private var base: String
    @State private var read: String
    @State private var write: String
    @State private var create: String
    @State private var test: String
    @State private var error = ""
    init(profile: SourceProfile, save: @escaping (SourceProfile?) -> Void) {
        self.profile = profile; self.save = save
        _repo=State(initialValue: profile.repo); _base=State(initialValue: profile.base)
        _read=State(initialValue: profile.read.joined(separator:"\n")); _write=State(initialValue: profile.write.joined(separator:"\n"))
        _create=State(initialValue: (profile.create ?? []).joined(separator:"\n"))
        _test=State(initialValue: profile.test.flatMap { try? String(data:JSONEncoder().encode($0), encoding:.utf8) } ?? "")
    }
    func paths(_ text:String) -> [String] { text.components(separatedBy:.newlines).map { $0.trimmingCharacters(in:.whitespaces) }.filter { !$0.isEmpty } }
    var body: some View {
        Form {
            Text("Source scope for new chats").font(.headline)
            Text("Carbon can read the files you select. Enter one relative path per line.").foregroundStyle(.secondary)
            TextField("Git checkout",text:$repo)
            TextField("Base checkout in project",text:$base)
            TextField("Read-only files",text:$read,axis:.vertical).lineLimit(2...5)
            TextField("Editable files",text:$write,axis:.vertical).lineLimit(2...5)
            TextField("New files",text:$create,axis:.vertical).lineLimit(1...5)
            TextField("Independent test argv (JSON, optional)",text:$test)
            Text("Without a supported independent test, edits are exported for local review.").font(.caption)
            if !error.isEmpty { Text(error).foregroundStyle(.red) }
            HStack {
                Button("Clear scope") { save(nil) }
                Spacer()
                Button("Cancel") { dismiss() }
                Button("Save") {
                    do {
                        let selectedTest = test.isEmpty ? nil : try JSONDecoder().decode([String].self,from:Data(test.utf8))
                        save(SourceProfile(repo:repo,base:base.isEmpty ? repo : base,read:paths(read),write:paths(write),create:paths(create),test:selectedTest))
                    } catch { self.error = "Use a JSON array of executable and argument strings." }
                }.buttonStyle(.borderedProminent)
            }
        }.padding().frame(minWidth:520)
    }
}

@main struct CarbonProjects: App {
    var body: some Scene { WindowGroup("Carbon Projects") { Content() }.defaultSize(width:750,height:530) }
}

struct StandardChat: Codable,Identifiable { var id:String; var title:String }
struct StandardListing: Codable { var chats:[StandardChat]; var next:String? }
@MainActor struct StandardPane: View {
    let projects:[Project]
    @Environment(\.dismiss) private var dismiss
    @State private var chatID:String?
    @State private var chats:[StandardChat]=[]
    @State private var search=""
    @State private var title=""
    @State private var project=""
    @State private var root=""
    @State private var cursor:String?
    @State private var busy=false
    @State private var notice=""
    func perform(_ action:@escaping @MainActor () async throws -> Void) {
        guard !busy else { return };busy=true;notice=""
        Task { do { try await action() } catch { notice=error.localizedDescription };busy=false }
    }
    func refresh(_ more:Bool=false) async throws {
        var request:[String:Any]=["search":search]
        if more,let cursor { request["cursor"]=cursor }
        let payload=try JSONDecoder().decode(StandardListing.self,from:await Backend.request("standard-list",request))
        chats=more ? chats+payload.chats : payload.chats;cursor=payload.next
    }
    func open(_ op:String,_ data:[String:Any]) async throws {
        let result=try await Backend.request(op,data)
        guard let v=try JSONSerialization.jsonObject(with:result) as? [String:String],let raw=v["url"],let u=URL(string:raw),
              u.scheme=="codex",u.host=="threads",let id=UUID(uuidString:String(u.path.dropFirst())),id.uuidString.lowercased()==v["thread"],
              NSWorkspace.shared.open(u) else { throw Failure(message:"Could not open this standard Codex chat.") }
        dismiss()
    }
    var body: some View {
        VStack(alignment:.leading,spacing:11) {
            HStack { Text("Standard Codex").font(.title2.bold());Spacer();Button("Done"){dismiss()} }
            Text("OpenAI model and signed-in plugins").foregroundStyle(.secondary)
            HStack {
                TextField("New chat title",text:$title)
                Picker("Project",selection:$project) { Text("No project").tag("");ForEach(projects){Text($0.name).tag($0.id)} }.frame(maxWidth:230)
                Button("Start") { perform { try await open("standard-new",["project":project,"root":root,"title":title]) } }.disabled(title.trimmingCharacters(in:.whitespaces).isEmpty)
            }
            if let p=projects.first(where:{$0.id==project}),p.roots.count>1 {
                Picker("Working folder",selection:$root) { ForEach(p.roots,id:\.self){Text($0).tag($0)} }
            }
            Divider()
            HStack { TextField("Search older OpenAI chats",text:$search).onSubmit{perform{try await refresh()}};Button("Search"){perform{try await refresh()}} }
            List(chats,selection:$chatID){c in Text(c.title).tag(c.id)}
            HStack {
                Button("Open in Codex"){if let chatID{perform{try await open("standard-open",["thread":chatID])}}}.disabled(chatID==nil)
                if cursor != nil { Button("Load more"){perform{try await refresh(true)}} }
                if busy { ProgressView().controlSize(.small) }
            }
            if !notice.isEmpty { Text(notice).foregroundStyle(.red).textSelection(.enabled) }
        }.padding(22).frame(minWidth:660,minHeight:435)
         .task{perform{try await refresh()}}
         .onChange(of:project){_,id in root=projects.first(where:{$0.id==id})?.roots.first ?? ""}
    }
}
