using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Security.Principal;
using System.Text;
using System.Threading;
using Autodesk.AutoCAD.ApplicationServices;
using Autodesk.AutoCAD.Colors;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;
using Autodesk.AutoCAD.Runtime;
#if NET8_0
using System.Text.Json;
#else
using System.Security.AccessControl;
using System.Web.Script.Serialization;
#endif
using AcApp = Autodesk.AutoCAD.ApplicationServices.Core.Application;
using AcException = Autodesk.AutoCAD.Runtime.Exception;

[assembly: ExtensionApplication(typeof(JiguangCad.Bridge))]
[assembly: CommandClass(typeof(JiguangCad.Bridge))]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

namespace JiguangCad
{
    public sealed class Bridge : IExtensionApplication
    {
        const int MaxMessage = 1024 * 1024;
        const string EditCommand = "JGCADEDIT";
        const string UndoCommand = "JGCAUNDO";
        static readonly int Pid = Process.GetCurrentProcess().Id;
        static readonly string PipeName = "jg-autocad-" + Pid + "-" + Guid.NewGuid().ToString("N");
        static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "jg-autocad-mcp");
        static readonly Dictionary<IntPtr, Scene> Scenes = new Dictionary<IntPtr, Scene>();
        static volatile bool stopping;
        static volatile Pending pending;
        static volatile NamedPipeServerStream listener;
        static string recordPath;

        sealed class Pending
        {
            internal readonly Dictionary<string, object> Args;
            internal readonly ManualResetEventSlim Done = new ManualResetEventSlim();
            internal readonly Stopwatch Clock = Stopwatch.StartNew();
            internal Dictionary<string, object> Reply;
            // 0 waiting, 1 scheduled, 2 started, 3 expired.
            internal int State;
            internal Pending(Dictionary<string, object> args) { Args = args; }
            internal void Complete(Dictionary<string, object> reply) { Reply = reply; Done.Set(); }
        }

        sealed class Scene
        {
            internal readonly string Id = Guid.NewGuid().ToString("N");
            internal readonly Document Doc;
            internal long Revision = 1;
            internal long UndoRevision;
            internal Scene(Document doc)
            {
                Doc = doc;
                doc.Database.ObjectModified += OnObject;
                doc.Database.ObjectAppended += OnObject;
                doc.Database.ObjectErased += OnErased;
                doc.CommandWillStart += OnCommand;
                doc.CommandEnded += OnCommand;
                doc.CommandCancelled += OnCommand;
                doc.CommandFailed += OnCommand;
                doc.LispWillStart += OnLisp;
                doc.LispEnded += OnLispFinished;
                doc.LispCancelled += OnLispFinished;
            }

            internal void Detach()
            {
                Doc.Database.ObjectModified -= OnObject;
                Doc.Database.ObjectAppended -= OnObject;
                Doc.Database.ObjectErased -= OnErased;
                Doc.CommandWillStart -= OnCommand;
                Doc.CommandEnded -= OnCommand;
                Doc.CommandCancelled -= OnCommand;
                Doc.CommandFailed -= OnCommand;
                Doc.LispWillStart -= OnLisp;
                Doc.LispEnded -= OnLispFinished;
                Doc.LispCancelled -= OnLispFinished;
            }

            void OnObject(object sender, ObjectEventArgs e) { Revision++; }
            void OnErased(object sender, ObjectErasedEventArgs e) { Revision++; }
            void OnLisp(object sender, LispWillStartEventArgs e) { Revision++; }
            void OnLispFinished(object sender, EventArgs e) { Revision++; }
            void OnCommand(object sender, CommandEventArgs e)
            {
                if (!string.Equals(e.GlobalCommandName, EditCommand, StringComparison.OrdinalIgnoreCase)
                    && !string.Equals(e.GlobalCommandName, UndoCommand, StringComparison.OrdinalIgnoreCase))
                    Revision++;
            }
        }

        public void Initialize()
        {
            stopping = false;
            var directory = Path.Combine(Root, "instances");
            Directory.CreateDirectory(directory);
            recordPath = Path.Combine(directory, PipeName + ".json");
            var stage = recordPath + ".tmp";
            File.WriteAllText(stage, Json.Encode(Data("pid", Pid, "pipe", PipeName)), new UTF8Encoding(false));
            File.Move(stage, recordPath);
            AcApp.DocumentManager.DocumentToBeDestroyed += DocumentClosing;
            AcApp.Idle += Idle;
            new Thread(Listen) { Name = "Jiguang AutoCAD pipe", IsBackground = true }.Start();
        }

        public void Terminate()
        {
            stopping = true;
            AcApp.Idle -= Idle;
            AcApp.DocumentManager.DocumentToBeDestroyed -= DocumentClosing;
            foreach (var scene in Scenes.Values) scene.Detach();
            Scenes.Clear();
            var pipe = listener;
            if (pipe != null) pipe.Dispose();
            if (recordPath != null) File.Delete(recordPath);
        }

        static void DocumentClosing(object sender, DocumentCollectionEventArgs e)
        {
            Scene tracked;
            var key = e.Document.UnmanagedObject;
            if (Scenes.TryGetValue(key, out tracked))
            {
                tracked.Detach();
                Scenes.Remove(key);
            }
        }

        static NamedPipeServerStream NewPipe()
        {
#if NET8_0
            return new NamedPipeServerStream(PipeName, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.CurrentUserOnly | PipeOptions.Asynchronous);
#else
            var security = new PipeSecurity();
            security.SetAccessRuleProtection(true, false);
            security.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User,
                PipeAccessRights.FullControl, AccessControlType.Allow));
            return new NamedPipeServerStream(PipeName, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 4096, 4096, security);
#endif
        }

        static void Listen()
        {
            while (!stopping)
            {
                try
                {
                    using (var pipe = NewPipe())
                    {
                        listener = pipe;
                        pipe.WaitForConnection();
                        if (stopping) return;
                        Pending work = null;
                        try
                        {
                            var request = Json.Decode(ReadFrame(pipe));
                            var op = Text(request, "op");
                            if (op == "ping")
                            {
                                WriteFrame(pipe, Data("ok", true, "result", Data("pid", Pid)));
                                continue;
                            }
                            if (!new[] { "discover", "info", "query", "capture", "edit", "undo", "export" }.Contains(op))
                                throw new ArgumentException("Unknown AutoCAD request");
                            work = new Pending(request);
                            pending = work;
                            if (!work.Done.Wait(TimeSpan.FromSeconds(12)))
                            {
                                var previous = Interlocked.CompareExchange(ref work.State, 3, 0);
                                if (previous == 1) previous = Interlocked.CompareExchange(ref work.State, 3, 1);
                                if (previous == 2)
                                {
                                    WriteFrame(pipe, Failure("UNKNOWN", "AutoCAD 操作已开始但尚未返回，请先核对图纸。"));
                                    work.Done.Wait();
                                    continue;
                                }
                                work.Complete(Failure("BUSY", "AutoCAD 窗口正在忙，本次未执行。"));
                            }
                            WriteFrame(pipe, work.Reply);
                        }
                        catch (System.Exception ex)
                        {
                            if (ex is ObjectDisposedException && stopping) return;
                            try { WriteFrame(pipe, Failure("BAD_INPUT", "AutoCAD 请求无效或连接已断开。")); }
                            catch (System.Exception) {}
                        }
                        finally
                        {
                            pending = null;
                        }
                    }
                }
                catch (ObjectDisposedException) { if (stopping) return; }
                catch (IOException) { if (!stopping) Thread.Sleep(100); }
            }
        }

        static string ReadFrame(Stream stream)
        {
            byte[] header = ReadBytes(stream, 4);
            int size = BitConverter.ToInt32(header, 0);
            if (size < 2 || size > MaxMessage) throw new IOException("Invalid message size");
            return new UTF8Encoding(false, true).GetString(ReadBytes(stream, size));
        }

        static byte[] ReadBytes(Stream stream, int length)
        {
            var buffer = new byte[length];
            int offset = 0;
            var clock = Stopwatch.StartNew();
            while (offset < length)
            {
                var wait = Math.Max(1, 2000 - (int)clock.ElapsedMilliseconds);
                var read = stream.ReadAsync(buffer, offset, length - offset);
                if (!read.Wait(wait) || read.Result == 0) throw new IOException("Incomplete AutoCAD frame");
                offset += read.Result;
            }
            return buffer;
        }

        static void WriteFrame(Stream stream, Dictionary<string, object> value)
        {
            byte[] data = Encoding.UTF8.GetBytes(Json.Encode(value));
            if (data.Length > MaxMessage)
                data = Encoding.UTF8.GetBytes(Json.Encode(Failure("RESULT_LIMIT", "AutoCAD 返回结果过大，请缩小查询范围。")));
            byte[] frame = new byte[data.Length + 4];
            Buffer.BlockCopy(BitConverter.GetBytes(data.Length), 0, frame, 0, 4);
            Buffer.BlockCopy(data, 0, frame, 4, data.Length);
            var send = stream.WriteAsync(frame, 0, frame.Length);
            if (!send.Wait(2000)) throw new IOException("AutoCAD response timed out");
        }

        static void Idle(object sender, EventArgs e)
        {
            var work = pending;
            if (work == null || work.State != 0 || work.Clock.ElapsedMilliseconds >= 11000) return;
            var doc = AcApp.DocumentManager.MdiActiveDocument;
            if (doc == null)
            {
                if (Interlocked.CompareExchange(ref work.State, 2, 0) == 0)
                    work.Complete(Failure("NO_DOCUMENT", "AutoCAD 没有活动图纸。"));
                return;
            }
            if (!doc.Editor.IsQuiescent) return;
            string op = Text(work.Args, "op");
            if (op == "edit" || op == "undo")
            {
                if (Interlocked.CompareExchange(ref work.State, 1, 0) != 0) return;
                try
                {
                    Check(Track(doc), work.Args, true);
                    doc.SendStringToExecute((op == "edit" ? EditCommand : UndoCommand) + " ", false, false, false);
                }
                catch (System.Exception ex)
                {
                    work.Complete(Failure("SCENE_GUARD", ex.Message));
                }
                return;
            }
            if (Interlocked.CompareExchange(ref work.State, 2, 0) != 0) return;
            Execute(work, doc);
        }

        static Scene Track(Document doc)
        {
            Scene scene;
            if (!Scenes.TryGetValue(doc.UnmanagedObject, out scene))
            {
                scene = new Scene(doc);
                Scenes.Add(doc.UnmanagedObject, scene);
            }
            return scene;
        }

        [CommandMethod(EditCommand, CommandFlags.Modal | CommandFlags.NoHistory)]
        public static void RunEdit() { RunCommand("edit"); }

        [CommandMethod(UndoCommand, CommandFlags.Modal | CommandFlags.NoHistory | CommandFlags.NoUndoMarker)]
        public static void RunUndo() { RunCommand("undo"); }

        static void RunCommand(string op)
        {
            var work = pending;
            if (work == null || Text(work.Args, "op") != op || work.Clock.ElapsedMilliseconds >= 11000
                || Interlocked.CompareExchange(ref work.State, 2, 1) != 1) return;
            Execute(work, AcApp.DocumentManager.MdiActiveDocument);
        }

        static void Execute(Pending work, Document doc)
        {
            try
            {
                if (doc == null) throw new InvalidOperationException("当前图纸已关闭。");
                var scene = Track(doc);
                var op = Text(work.Args, "op");
                if (op != "discover") Check(scene, work.Args, op == "edit" || op == "undo" || op == "export");
                Dictionary<string, object> result;
                switch (op)
                {
                    case "discover": result = Describe(scene, false); break;
                    case "info": result = Describe(scene, true); break;
                    case "query": result = Query(scene, work.Args); break;
                    case "capture": result = Capture(scene, work.Args); break;
                    case "edit": result = Edit(scene, work.Args); break;
                    case "undo": result = Undo(scene); break;
                    case "export": result = Export(scene, work.Args); break;
                    default: throw new InvalidOperationException("不支持的 AutoCAD 操作。");
                }
                work.Complete(Data("ok", true, "result", result));
            }
            catch (AcException ex)
            {
                work.Complete(Failure("AUTOCAD", "AutoCAD 拒绝操作（" + ex.ErrorStatus + "）。"));
            }
            catch (System.Exception ex)
            {
                work.Complete(Failure("SCENE_GUARD", ex.Message));
            }
        }

        static string DocPath(Document doc)
        {
            return doc.IsNamedDrawing ? Path.GetFullPath(doc.Name) : "";
        }

        static void Check(Scene scene, Dictionary<string, object> args, bool writing)
        {
            var doc = scene.Doc;
            if (Integer(args, "pid", 1, int.MaxValue) != Pid || Text(args, "id") != scene.Id
                || !string.Equals(DocPath(doc), Text(args, "path", ""), StringComparison.OrdinalIgnoreCase)
                || doc.UnmanagedObject != AcApp.DocumentManager.MdiActiveDocument.UnmanagedObject)
                throw new InvalidOperationException("目标 AutoCAD 图纸已切换，请重新选择软件场景。");
            if (writing && Integer(args, "revision", 1, long.MaxValue) != scene.Revision)
                throw new InvalidOperationException("图纸版本已变化，本次未操作，请重新读取。");
            if (writing && Text(args, "op") != "export" && doc.IsReadOnly)
                throw new InvalidOperationException("当前 AutoCAD 图纸是只读的。");
        }

        static Dictionary<string, object> Describe(Scene scene, bool detail)
        {
            var doc = scene.Doc;
            var db = doc.Database;
            var output = Data("pid", Pid, "id", scene.Id, "path", DocPath(doc), "count", null,
                "version", AcApp.GetSystemVariable("ACADVER").ToString(), "revision", scene.Revision);
            if (!detail) return output;
            using (var tx = db.TransactionManager.StartOpenCloseTransaction())
            {
                var layers = (LayerTable)tx.GetObject(db.LayerTableId, OpenMode.ForRead);
                var current = (LayerTableRecord)tx.GetObject(db.Clayer, OpenMode.ForRead);
                var selected = doc.Editor.SelectImplied();
                var selectedIds = selected.Value == null ? new ObjectId[0] : selected.Value.GetObjectIds();
                output["units"] = db.Insunits.ToString();
                output["readOnly"] = doc.IsReadOnly;
                output["activeLayer"] = current.Name;
                output["layout"] = LayoutManager.Current.CurrentLayout;
                output["layers"] = layers.Cast<ObjectId>().Take(256).Select(
                    id => (object)LayerInfo((LayerTableRecord)tx.GetObject(id, OpenMode.ForRead))).ToArray();
                output["selection"] = selectedIds.Take(200).Select(id => id.Handle.ToString()).ToArray();
                output["selectionCount"] = selectedIds.Length;
                output["undoAvailable"] = scene.UndoRevision != 0 && scene.UndoRevision == scene.Revision;
                tx.Commit();
            }
            return output;
        }

        static Dictionary<string, object> LayerInfo(LayerTableRecord layer)
        {
            return Data("name", layer.Name, "colorIndex", layer.Color.ColorIndex, "off", layer.IsOff,
                "frozen", layer.IsFrozen, "locked", layer.IsLocked);
        }

        static Dictionary<string, object> Query(Scene scene, Dictionary<string, object> args)
        {
            var db = scene.Doc.Database;
            var result = new List<object>();
            var requested = new HashSet<string>(List(args, "handles", 250, false).Select(v => HandleText(v)), StringComparer.OrdinalIgnoreCase);
            var layers = new HashSet<string>(List(args, "layers", 64, false).Select(v => StringValue(v, 255)), StringComparer.OrdinalIgnoreCase);
            var bbox = List(args, "bbox", 4, false).Select(v => NumberValue(v)).ToArray();
            if (bbox.Length != 0 && (bbox.Length != 4 || bbox[0] > bbox[2] || bbox[1] > bbox[3]))
                throw new ArgumentException("区域坐标需为 [minX,minY,maxX,maxY]。");
            int offset = (int)Integer(args, "offset", 0, 1000000, 0);
            int limit = (int)Integer(args, "limit", 1, 200, 80);
            bool more = false;
            int matched = 0;
            using (var tx = db.TransactionManager.StartOpenCloseTransaction())
            {
                IEnumerable<ObjectId> source = requested.Count > 0
                    ? requested.Select(value => Lookup(db, value))
                    : ((BlockTableRecord)tx.GetObject(db.CurrentSpaceId, OpenMode.ForRead)).Cast<ObjectId>();
                foreach (var id in source)
                {
                    if (id.IsNull || id.IsErased) continue;
                    var entity = tx.GetObject(id, OpenMode.ForRead) as Entity;
                    if (entity == null || (layers.Count > 0 && !layers.Contains(entity.Layer))) continue;
                    Extents3d? box = Bounds(entity);
                    if (bbox.Length > 0 && (!box.HasValue || box.Value.MinPoint.X > bbox[2]
                        || box.Value.MaxPoint.X < bbox[0] || box.Value.MinPoint.Y > bbox[3]
                        || box.Value.MaxPoint.Y < bbox[1])) continue;
                    if (matched++ < offset) continue;
                    if (result.Count == limit) { more = true; break; }
                    result.Add(EntityInfo(entity, box, tx));
                }
                tx.Commit();
            }
            return Data("revision", scene.Revision, "entities", result, "nextOffset", more ? (object)(offset + result.Count) : null);
        }

        static Extents3d? Bounds(Entity entity)
        {
            try { return entity.GeometricExtents; }
            catch (AcException) { return null; }
        }

        static Dictionary<string, object> EntityInfo(Entity entity, Extents3d? bounds, Transaction tx)
        {
            var item = Data("handle", entity.Handle.ToString(), "type", entity.GetRXClass().DxfName,
                "layer", entity.Layer, "colorIndex", entity.ColorIndex);
            if (bounds.HasValue) item["bounds"] = new[] { Vec(bounds.Value.MinPoint), Vec(bounds.Value.MaxPoint) };
            var line = entity as Line;
            var arc = entity as Arc;
            var circle = entity as Circle;
            var polyline = entity as Polyline;
            var text = entity as DBText;
            var mtext = entity as MText;
            var dimension = entity as Dimension;
            var block = entity as BlockReference;
            if (line != null) { item["start"] = Vec(line.StartPoint); item["end"] = Vec(line.EndPoint); }
            if (arc != null)
            {
                item["center"] = Vec(arc.Center);
                item["radius"] = arc.Radius;
                item["startAngleDeg"] = arc.StartAngle * 180 / Math.PI;
                item["endAngleDeg"] = arc.EndAngle * 180 / Math.PI;
            }
            if (circle != null) { item["center"] = Vec(circle.Center); item["radius"] = circle.Radius; }
            if (polyline != null)
            {
                item["closed"] = polyline.Closed;
                item["vertexCount"] = polyline.NumberOfVertices;
                item["vertices"] = Enumerable.Range(0, Math.Min(100, polyline.NumberOfVertices))
                    .Select(i => Vec(polyline.GetPoint3dAt(i))).ToArray();
            }
            if (text != null) { item["text"] = Clip(text.TextString); item["position"] = Vec(text.Position); }
            if (mtext != null) { item["text"] = Clip(mtext.Contents); item["position"] = Vec(mtext.Location); }
            if (dimension != null) { item["text"] = Clip(dimension.DimensionText); item["measurement"] = dimension.Measurement; }
            if (block != null)
            {
                var record = (BlockTableRecord)tx.GetObject(block.IsDynamicBlock ? block.DynamicBlockTableRecord : block.BlockTableRecord, OpenMode.ForRead);
                item["name"] = record.Name;
                item["position"] = Vec(block.Position);
            }
            return item;
        }

        static Dictionary<string, object> Edit(Scene scene, Dictionary<string, object> request)
        {
            var db = scene.Doc.Database;
            var operations = List(request, "operations", 100, true);
            var created = new List<object>();
            var updated = new List<object>();
            var deleted = new List<object>();
            var layerChanges = new List<object>();
            using (var tx = db.TransactionManager.StartTransaction())
            {
                var space = (BlockTableRecord)tx.GetObject(db.CurrentSpaceId, OpenMode.ForWrite);
                int i = 0;
                foreach (var raw in operations)
                {
                    i++;
                    var args = raw as Dictionary<string, object>;
                    if (args == null) throw new ArgumentException("每个操作必须是对象。");
                    try
                    {
                        var type = Text(args, "type");
                        if (type == "layer") { layerChanges.Add(EditLayer(db, tx, args)); continue; }
                        if (type == "modify" || type == "move" || type == "delete")
                        {
                            var id = Lookup(db, HandleText(Text(args, "handle")));
                            if (id.IsNull || id.IsErased) throw new InvalidOperationException("指定句柄不存在。");
                            var entity = tx.GetObject(id, OpenMode.ForWrite, false, false) as Entity;
                            if (entity == null || entity.OwnerId != db.CurrentSpaceId)
                                throw new InvalidOperationException("仅能修改活动空间中的独立实体。");
                            if (type == "delete")
                            {
                                deleted.Add(entity.Handle.ToString());
                                entity.Erase();
                                continue;
                            }
                            if (type == "move" || args.ContainsKey("delta"))
                            {
                                var delta = Point(args, "delta");
                                entity.TransformBy(Matrix3d.Displacement(delta.GetAsVector()));
                            }
                            if (type == "modify")
                            {
                                ApplyStyle(db, tx, entity, args);
                                if (args.ContainsKey("text"))
                                {
                                    var text = entity as DBText;
                                    var mtext = entity as MText;
                                    var dim = entity as Dimension;
                                    if (text != null) text.TextString = Text(args, "text", "");
                                    else if (mtext != null) mtext.Contents = Text(args, "text", "");
                                    else if (dim != null) dim.DimensionText = Text(args, "text", "");
                                    else throw new ArgumentException("此实体类型没有可修改的文字。");
                                }
                            }
                            updated.Add(EntityInfo(entity, Bounds(entity), tx));
                            continue;
                        }
                        created.Add(Create(db, tx, space, type, args));
                    }
                    catch (System.Exception ex)
                    {
                        throw new InvalidOperationException("第 " + i + " 项未完成，本批已回滚。 " + ex.Message);
                    }
                }
                tx.Commit();
            }
            scene.Revision++;
            scene.UndoRevision = scene.Revision;
            var result = Data("revision", scene.Revision, "created", created, "updated", updated,
                "deleted", deleted, "layers", layerChanges, "undoAvailable", true, "verified", false);
            try
            {
                Check(scene, request, false);
                using (var read = db.TransactionManager.StartOpenCloseTransaction())
                {
                    var removed = new HashSet<string>(deleted.Cast<string>(), StringComparer.OrdinalIgnoreCase);
                    foreach (var item in created.Concat(updated).Cast<Dictionary<string, object>>())
                    {
                        string handle = (string)item["handle"];
                        if (removed.Contains(handle)) continue;
                        var id = Lookup(db, handle);
                        if (id.IsNull || id.IsErased) throw new InvalidOperationException("无法核对保留下来的图元。");
                        var node = read.GetObject(id, OpenMode.ForRead) as Entity;
                        if (node == null || node.OwnerId != db.CurrentSpaceId)
                            throw new InvalidOperationException("图元所属空间发生变化。");
                    }
                    foreach (var handle in removed)
                    {
                        var id = Lookup(db, handle);
                        if (!id.IsNull && !id.IsErased) throw new InvalidOperationException("无法核对删除结果。");
                    }
                    read.Commit();
                }
                result["verified"] = true;
            }
            catch (System.Exception ex)
            {
                result["warning"] = "批次已提交，写后复核未完成。请重新读取场景，避免重发。 " + ex.Message;
            }
            return result;
        }

        static Dictionary<string, object> Create(Database db, Transaction tx, BlockTableRecord space,
            string type, Dictionary<string, object> args)
        {
            Entity entity;
            switch (type)
            {
                case "line": entity = new Line(Point(args, "start"), Point(args, "end")); break;
                case "circle": entity = new Circle(Point(args, "center"), Vector3d.ZAxis, Positive(args, "radius")); break;
                case "arc": entity = new Arc(Point(args, "center"), Positive(args, "radius"),
                    Number(args, "startDeg") * Math.PI / 180, Number(args, "endDeg") * Math.PI / 180); break;
                case "polyline":
                    var vertices = List(args, "vertices", 4096, true);
                    if (vertices.Length < 2) throw new ArgumentException("多段线至少需要两个顶点。");
                    var points = vertices.Select(v => PointValue(v)).ToArray();
                    if (points.Any(p => p.Z != points[0].Z)) throw new ArgumentException("多段线顶点需位于同一高度。");
                    var polyline = new Polyline(points.Length) { Closed = Bool(args, "closed"), Elevation = points[0].Z };
                    for (int i = 0; i < points.Length; i++) polyline.AddVertexAt(i, new Point2d(points[i].X, points[i].Y), 0, 0, 0);
                    entity = polyline;
                    break;
                case "text":
                    entity = new DBText { Position = Point(args, "position"), Height = Positive(args, "height"),
                        TextString = Text(args, "text"), Rotation = Number(args, "rotateDeg", 0) * Math.PI / 180 };
                    break;
                case "dimension":
                    entity = new AlignedDimension(Point(args, "start"), Point(args, "end"), Point(args, "dimensionLine"),
                        Text(args, "text", ""), db.Dimstyle);
                    break;
                case "block":
                    var blocks = (BlockTable)tx.GetObject(db.BlockTableId, OpenMode.ForRead);
                    string name = Text(args, "name");
                    if (name.StartsWith("*", StringComparison.Ordinal) || !blocks.Has(name))
                        throw new ArgumentException("块定义不存在或不能直接插入。");
                    var record = (BlockTableRecord)tx.GetObject(blocks[name], OpenMode.ForRead);
                    if (record.IsLayout || record.IsFromExternalReference) throw new ArgumentException("不能插入布局或外部参照。");
                    double scale = Positive(args, "scale", 1);
                    entity = new BlockReference(Point(args, "position"), record.ObjectId) {
                        ScaleFactors = new Scale3d(scale), Rotation = Number(args, "rotateDeg", 0) * Math.PI / 180 };
                    break;
                case "hatch": return Hatch(db, tx, space, args);
                default: throw new ArgumentException("未知的图元类型。");
            }
            using (entity)
            {
                entity.SetDatabaseDefaults(db);
                // The DB defaults include the text style and layer. Preserve the supplied geometry.
                ApplyStyle(db, tx, entity, args);
                space.AppendEntity(entity);
                tx.AddNewlyCreatedDBObject(entity, true);
                return EntityInfo(entity, Bounds(entity), tx);
            }
        }

        static Dictionary<string, object> Hatch(Database db, Transaction tx, BlockTableRecord space, Dictionary<string, object> args)
        {
            var boundaries = List(args, "boundaries", 64, true);
            using (var hatch = new Hatch())
            {
                hatch.SetDatabaseDefaults(db);
                ApplyStyle(db, tx, hatch, args);
                space.AppendEntity(hatch);
                tx.AddNewlyCreatedDBObject(hatch, true);
                hatch.SetHatchPattern(HatchPatternType.PreDefined, Text(args, "pattern", "SOLID"));
                hatch.PatternScale = Positive(args, "scale", 1);
                hatch.Associative = false;
                for (int i = 0; i < boundaries.Length; i++)
                {
                    var id = Lookup(db, HandleText(boundaries[i]));
                    var curve = id.IsNull || id.IsErased ? null : tx.GetObject(id, OpenMode.ForRead) as Curve;
                    if (curve == null || !curve.Closed || curve.OwnerId != db.CurrentSpaceId)
                        throw new ArgumentException("填充边界必须是当前空间的闭合曲线。");
                    hatch.AppendLoop(i == 0 ? HatchLoopTypes.Outermost : HatchLoopTypes.Default,
                        new ObjectIdCollection(new[] { id }));
                }
                hatch.EvaluateHatch(true);
                return EntityInfo(hatch, Bounds(hatch), tx);
            }
        }

        static void ApplyStyle(Database db, Transaction tx, Entity entity, Dictionary<string, object> args)
        {
            if (args.ContainsKey("layer"))
            {
                var layers = (LayerTable)tx.GetObject(db.LayerTableId, OpenMode.ForRead);
                var name = Text(args, "layer");
                if (!layers.Has(name)) throw new ArgumentException("指定图层不存在。");
                var layer = (LayerTableRecord)tx.GetObject(layers[name], OpenMode.ForRead);
                if (layer.IsLocked || layer.IsDependent) throw new ArgumentException("不能写入锁定图层或外部参照图层。");
                entity.LayerId = layer.ObjectId;
            }
            if (args.ContainsKey("colorIndex")) entity.ColorIndex = (int)Integer(args, "colorIndex", 0, 256);
        }

        static Dictionary<string, object> EditLayer(Database db, Transaction tx, Dictionary<string, object> args)
        {
            var layers = (LayerTable)tx.GetObject(db.LayerTableId, OpenMode.ForRead);
            var name = Text(args, "name");
            SymbolUtilityServices.ValidateSymbolName(name, false);
            LayerTableRecord layer;
            if (layers.Has(name))
                layer = (LayerTableRecord)tx.GetObject(layers[name], OpenMode.ForWrite);
            else
            {
                layers.UpgradeOpen();
                layer = new LayerTableRecord { Name = name };
                layers.Add(layer);
                tx.AddNewlyCreatedDBObject(layer, true);
            }
            if (layer.IsDependent) throw new ArgumentException("不允许修改外部参照图层。");
            if (args.ContainsKey("rename"))
            {
                if (layer.Name.Equals("0", StringComparison.OrdinalIgnoreCase)
                    || layer.Name.Equals("Defpoints", StringComparison.OrdinalIgnoreCase))
                    throw new ArgumentException("不能重命名 AutoCAD 默认图层。");
                var rename = Text(args, "rename");
                SymbolUtilityServices.ValidateSymbolName(rename, false);
                layer.Name = rename;
            }
            if (args.ContainsKey("colorIndex"))
                layer.Color = Color.FromColorIndex(ColorMethod.ByAci, (short)Integer(args, "colorIndex", 1, 255));
            if (args.ContainsKey("off")) layer.IsOff = Bool(args, "off");
            if (args.ContainsKey("frozen")) layer.IsFrozen = Bool(args, "frozen");
            if (args.ContainsKey("locked")) layer.IsLocked = Bool(args, "locked");
            return LayerInfo(layer);
        }

        static Dictionary<string, object> Undo(Scene scene)
        {
            if (scene.UndoRevision == 0 || scene.UndoRevision != scene.Revision)
                throw new InvalidOperationException("上批极光操作后场景已有变化，请在 AutoCAD 中核对后撤销。");
            scene.UndoRevision = 0;
            scene.Doc.Editor.Command("_.U");
            scene.Revision++;
            return Data("revision", scene.Revision, "undone", true);
        }

        static Dictionary<string, object> Capture(Scene scene, Dictionary<string, object> args)
        {
            var cache = Path.Combine(Root, "captures");
            Directory.CreateDirectory(cache);
            var path = Path.Combine(cache, Guid.NewGuid().ToString("N") + ".png");
            uint width = (uint)Integer(args, "width", 128, 2048, 1440);
            uint height = (uint)Integer(args, "height", 128, 1536, 900);
            using (var image = scene.Doc.CapturePreviewImage(width, height))
            {
                if (image == null) throw new InvalidOperationException("AutoCAD 未返回活动视口图像。");
                image.Save(path, System.Drawing.Imaging.ImageFormat.Png);
            }
            return Data("file", path, "mime_type", "image/png", "revision", scene.Revision);
        }

        static Dictionary<string, object> Export(Scene scene, Dictionary<string, object> args)
        {
            var requested = Text(args, "output");
            var path = Path.GetFullPath(requested);
            var directory = Path.GetDirectoryName(path);
            var extension = Path.GetExtension(path).ToLowerInvariant();
            if (!Path.IsPathRooted(requested) || !Path.GetFullPath(requested).Equals(requested, StringComparison.OrdinalIgnoreCase)
                || path.StartsWith("\\\\", StringComparison.Ordinal) || path.Substring(2).Contains(":")
                || (extension != ".dwg" && extension != ".dxf") || !Directory.Exists(directory)
                || File.Exists(path) || Directory.Exists(path))
                throw new ArgumentException("输出须是已存在本地目录下尚未使用的 DWG 或 DXF 文件名。");
            var stage = Path.Combine(directory, ".jg-" + Guid.NewGuid().ToString("N") + extension);
            try
            {
                using (scene.Doc.LockDocument())
                {
                    Check(scene, args, true);
                    using (var copy = scene.Doc.Database.Wblock())
                    {
                        if (extension == ".dxf") copy.DxfOut(stage, 16, DwgVersion.Current);
                        else copy.SaveAs(stage, DwgVersion.Current);
                    }
                }
                File.Move(stage, path);
            }
            finally
            {
                if (File.Exists(stage)) File.Delete(stage);
            }
            return Data("file", path, "revision", scene.Revision);
        }

        static ObjectId Lookup(Database db, string raw)
        {
            long handle;
            if (!long.TryParse(raw, NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out handle) || handle <= 0)
                throw new ArgumentException("无效的 AutoCAD 实体句柄。");
            ObjectId id;
            return db.TryGetObjectId(new Handle(handle), out id) ? id : ObjectId.Null;
        }

        static double[] Vec(Point3d point) { return new[] { point.X, point.Y, point.Z }; }
        static string Clip(string value) { return value == null || value.Length <= 400 ? value : value.Substring(0, 400); }
        static string HandleText(object value) { return StringValue(value, 16); }
        static string StringValue(object value, int length = 4096)
        {
            var text = value as string;
            if (text == null || text.Length > length || text.Contains("\0"))
                throw new ArgumentException("字符串参数无效。");
            return text;
        }
        static string Text(Dictionary<string, object> input, string name, string fallback = null)
        {
            object v;
            if (input.TryGetValue(name, out v)) return StringValue(v);
            if (fallback != null) return fallback;
            throw new ArgumentException("缺少 " + name + "。");
        }
        static bool Bool(Dictionary<string, object> input, string name)
        {
            object v;
            if (!input.TryGetValue(name, out v)) return false;
            if (!(v is bool)) throw new ArgumentException(name + " 须为布尔值。");
            return (bool)v;
        }
        static object[] List(Dictionary<string, object> input, string name, int limit, bool required)
        {
            object value;
            if (!input.TryGetValue(name, out value))
            {
                if (required) throw new ArgumentException("缺少 " + name + "。");
                return new object[0];
            }
            var values = value as IList;
            if (values == null || values.Count > limit || (required && values.Count == 0))
                throw new ArgumentException(name + " 项数无效。");
            return values.Cast<object>().ToArray();
        }
        static Point3d Point(Dictionary<string, object> input, string name)
        {
            object value;
            if (!input.TryGetValue(name, out value)) throw new ArgumentException("缺少 " + name + "。");
            return PointValue(value);
        }
        static Point3d PointValue(object value)
        {
            var list = value as IList;
            if (list == null || (list.Count != 2 && list.Count != 3)) throw new ArgumentException("坐标必须有 2 或 3 个数值。");
            return new Point3d(NumberValue(list[0]), NumberValue(list[1]), list.Count == 3 ? NumberValue(list[2]) : 0);
        }
        static long Integer(Dictionary<string, object> input, string name, long min, long max, long? fallback = null)
        {
            object value;
            if (!input.TryGetValue(name, out value) && fallback.HasValue) return fallback.Value;
            if (!(value is int) && !(value is long)) throw new ArgumentException(name + " 须为整数。");
            long n = Convert.ToInt64(value, CultureInfo.InvariantCulture);
            if (n < min || n > max) throw new ArgumentException(name + " 超出有效范围。");
            return n;
        }
        static double Number(Dictionary<string, object> input, string name, double? fallback = null)
        {
            object value;
            if (!input.TryGetValue(name, out value) && fallback.HasValue) return fallback.Value;
            return NumberValue(value);
        }
        static double Positive(Dictionary<string, object> input, string name, double? fallback = null)
        {
            double n = Number(input, name, fallback);
            if (n <= 0) throw new ArgumentException(name + " 须为正数。");
            return n;
        }
        static double NumberValue(object value)
        {
            if (!(value is int) && !(value is long) && !(value is decimal) && !(value is double))
                throw new ArgumentException("需要有限数值。");
            double n = Convert.ToDouble(value, CultureInfo.InvariantCulture);
            if (double.IsNaN(n) || Math.Abs(n) > 1e12) throw new ArgumentException("数值超出有效范围。");
            return n;
        }
        static Dictionary<string, object> Failure(string code, string message)
        {
            return Data("ok", false, "code", code, "message", message);
        }
        static Dictionary<string, object> Data(params object[] values)
        {
            var result = new Dictionary<string, object>(StringComparer.Ordinal);
            for (int i = 0; i < values.Length; i += 2) result.Add((string)values[i], values[i + 1]);
            return result;
        }

        static class Json
        {
#if NET8_0
            internal static string Encode(Dictionary<string, object> value) { return JsonSerializer.Serialize(value); }
            internal static Dictionary<string, object> Decode(string value)
            {
                try
                {
                    using (var doc = JsonDocument.Parse(value, new JsonDocumentOptions { MaxDepth = 32 }))
                    {
                        var data = Read(doc.RootElement) as Dictionary<string, object>;
                        if (data == null) throw new ArgumentException("Invalid AutoCAD JSON");
                        return data;
                    }
                }
                catch (JsonException ex) { throw new ArgumentException("Invalid AutoCAD JSON", ex); }
            }
            static object Read(JsonElement value)
            {
                switch (value.ValueKind)
                {
                    case JsonValueKind.Object: return value.EnumerateObject().ToDictionary(p => p.Name, p => Read(p.Value), StringComparer.Ordinal);
                    case JsonValueKind.Array: return value.EnumerateArray().Select(Read).ToArray();
                    case JsonValueKind.String: return value.GetString();
                    case JsonValueKind.Number:
                        long integer;
                        return value.TryGetInt64(out integer) ? (object)integer : value.GetDouble();
                    case JsonValueKind.True: return true;
                    case JsonValueKind.False: return false;
                    default: return null;
                }
            }
#else
            static JavaScriptSerializer Serializer()
            {
                return new JavaScriptSerializer { MaxJsonLength = MaxMessage, RecursionLimit = 32 };
            }
            internal static string Encode(Dictionary<string, object> value) { return Serializer().Serialize(value); }
            internal static Dictionary<string, object> Decode(string value)
            {
                var result = Serializer().DeserializeObject(value) as Dictionary<string, object>;
                if (result == null) throw new ArgumentException("Invalid AutoCAD JSON");
                return result;
            }
#endif
        }
    }
}
