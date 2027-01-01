// Inbound instances (Stage In): definitions table and idef.* groups become
// graph-side Rhino definitions and GH_InstanceReference items.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.CompilerServices;
using Grasshopper.Kernel.Types;
using Grasshopper.Rhinoceros.Model;
using Rhino.Geometry;
using Stageloom.Core;

namespace Stageloom
{
    internal static class InstanceBuild
    {
        private sealed class DefinitionIndexBox
        {
            public long Index;
        }

        private static readonly ConditionalWeakTable<ModelInstanceDefinition, DefinitionIndexBox>
            DefinitionIndexes = new ConditionalWeakTable<ModelInstanceDefinition, DefinitionIndexBox>();

        internal static void RegisterDefinition(ModelInstanceDefinition definition, long index)
        {
            if (definition == null) return;
            DefinitionIndexes.Remove(definition);
            var box = new DefinitionIndexBox();
            box.Index = index;
            DefinitionIndexes.Add(definition, box);
        }

        internal static bool TryDefinitionIndex(ModelInstanceDefinition definition, out long index)
        {
            index = -1;
            if (definition == null) return false;
            DefinitionIndexBox box;
            if (!DefinitionIndexes.TryGetValue(definition, out box)) return false;
            index = box.Index;
            return true;
        }
        /// <summary>Definition rows and transforms, decoded; both halves are
        /// all-or-nothing and the wire translation is scaled to document units.</summary>
        public static bool ReadRows(DecodedFrame frame, string prefix, double scale,
                                    out long[] refDef, out List<Transform> transforms,
                                    Action<string> note = null)
        {
            refDef = null;
            transforms = null;
            Section refs = frame.Find(prefix + "inst.ref_def");
            Section mats = frame.Find(prefix + "inst.transforms");
            string where = string.IsNullOrEmpty(prefix) ? "inst" : prefix + "inst";
            if (refs == null && mats == null) return false;
            if (refs == null || mats == null)
            {
                RowNote(note, where, mats == null ? "inst.transforms is missing"
                                                  : "inst.ref_def is missing");
                return false;
            }

            string problem = RowSectionProblem(refs, "u32");
            if (problem == null) problem = RowSectionProblem(mats, "f32");
            if (problem != null)
            {
                RowNote(note, where, problem);
                return false;
            }
            if (mats.ByteLength % 64 != 0)
            {
                RowNote(note, where, "inst.transforms holds " + mats.ByteLength
                    + " bytes; each row is 16 f32 values");
                return false;
            }

            uint[] defs = refs.ToU32();
            float[] raw = mats.ToFloats();
            int rows = raw.Length / 16;
            if (defs.Length != rows)
            {
                RowNote(note, where, defs.Length + " definition indices for "
                    + rows + " transform row(s)");
                return false;
            }
            if (rows == 0) return false;

            refDef = new long[rows];
            transforms = new List<Transform>(rows);
            for (int i = 0; i < rows; i++)
            {
                refDef[i] = defs[i];
                var m = new float[16];
                Array.Copy(raw, i * 16, m, 0, 16);
                transforms.Add(Conversion.TransformFromWire(m, scale));
            }
            return true;
        }

        private static string RowSectionProblem(Section section, string dtype)
        {
            if (section.Dtype != dtype)
                return section.Name + " must be " + dtype + ", not "
                    + (section.Dtype ?? "(missing)");
            if (!section.HasBytes) return section.Name + " has no bytes";
            if (section.ByteLength % 4 != 0)
                return section.Name + " length " + section.ByteLength
                    + " is not a multiple of 4";
            return null;
        }

        private static void RowNote(Action<string> note, string where, string problem)
        {
            if (note != null) note("instance rows " + where + ": " + problem);
        }

        /// <summary>Append the frame's instances as GH_InstanceReference items;
        /// a definitions table without readable rows is a note, not silence.</summary>
        public static void Build(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 List<IGH_Goo> geometry, Action<string> note)
        {
            Build(frame, scale, attributes, geometry, note, note);
        }

        /// <summary>Append instances with a separate warning channel for raw
        /// geometry whose original float locations fail Rhino's validity check.</summary>
        public static void Build(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 List<IGH_Goo> geometry, Action<string> note,
                                 Action<string> warning)
        {
            Build(frame, scale, attributes, geometry, note, warning, null);
        }

        public static void Build(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 List<IGH_Goo> geometry, Action<string> note,
                                 Action<string> warning, StageMetadataProvider metadata)
        {
            if (Json.Get(frame.Header, "definitions") == null) return;

            var builder = new DefinitionBuilder(frame, scale, attributes, note, warning, metadata);
            long[] refDef;
            List<Transform> transforms;
            if (!ReadRows(frame, "", scale, out refDef, out transforms, note))
            {
                if (frame.Find("inst.ref_def") == null
                    && frame.Find("inst.transforms") == null && note != null)
                    note("definitions arrived without instance rows");
                return;
            }

            Transform rootTransform = Transform.Identity;
            bool hasRoot = metadata != null
                && metadata.RootTransform(scale, out rootTransform)
                && !StageObjectCarrier.IsIdentityTransform(rootTransform);
            for (int row = 0; row < refDef.Length; row++)
            {
                ModelInstanceDefinition definition = builder.Definition(refDef[row]);
                if (definition == null) continue;
                Transform placement = transforms[row];
                if (hasRoot) placement = rootTransform * placement;
                var reference = new InstanceReferenceGeometry(
                    builder.ReferenceId(refDef[row]), placement);
                var goo = new GH_InstanceReference(reference, definition);
                string attachment = metadata == null ? ""
                    : metadata.PlacementAttachment(row);
                IGH_Goo outputGoo = StageObjectCarrier.EnsureModel(goo, attachment, scale);
                geometry.Add(outputGoo ?? (IGH_Goo)goo);
            }
        }
    }

    /// <summary>Builds the frame's definitions graph-side, children first.</summary>
    internal class DefinitionBuilder
    {
        private readonly DecodedFrame _frame;
        private readonly double _scale;
        private readonly List<Dictionary<string, object>> _attributes;
        private readonly Action<string> _note;
        private readonly Action<string> _warning;
        private readonly DefinitionPlanner _planner;
        private readonly HashSet<long> _invalidDefinitions = new HashSet<long>();
        private readonly Dictionary<long, ModelInstanceDefinition> _done =
            new Dictionary<long, ModelInstanceDefinition>();
        private readonly Dictionary<long, Guid> _referenceIds = new Dictionary<long, Guid>();
        private readonly HashSet<long> _visiting = new HashSet<long>();
        private readonly HashSet<Dictionary<string, object>> _badDescriptors =
            new HashSet<Dictionary<string, object>>();
        private readonly Dictionary<long, bool> _preflighted = new Dictionary<long, bool>();
        private readonly HashSet<long> _preflightVisiting = new HashSet<long>();
        private readonly HashSet<string> _blockedEdges = new HashSet<string>();
        private readonly HashSet<string> _reported = new HashSet<string>(StringComparer.Ordinal);
        private readonly Dictionary<long, string> _contentHashes = new Dictionary<long, string>();
        private readonly HashSet<long> _hashing = new HashSet<long>();
        private readonly StageMetadataProvider _metadata;

        public DefinitionBuilder(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 Action<string> note)
            : this(frame, scale, attributes, note, note)
        {
        }

        public DefinitionBuilder(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 Action<string> note, Action<string> warning)
            : this(frame, scale, attributes, note, warning, null)
        {
        }

        public DefinitionBuilder(DecodedFrame frame, double scale,
                                 List<Dictionary<string, object>> attributes,
                                 Action<string> note, Action<string> warning,
                                 StageMetadataProvider metadata)
        {
            _frame = frame;
            _scale = scale;
            _attributes = attributes;
            _note = note;
            _warning = warning;
            _metadata = metadata;
            _planner = new DefinitionPlanner(frame, Note);
            ValidateDescriptors();
        }

        /// <summary>The id shared by every reference to one definition.</summary>
        public Guid ReferenceId(long index)
        {
            Guid id;
            if (!_referenceIds.TryGetValue(index, out id))
            {
                id = Guid.NewGuid();
                _referenceIds[index] = id;
            }
            return id;
        }

        /// <summary>The validated, cached plan of a definition, or null with notes.</summary>
        internal DefinitionPlan Plan(long index)
        {
            return _planner.Plan(index);
        }

        /// <summary>Build one definition, children first. A multi-part definition
        /// with no geometry is still a definition; a single-part empty one is skipped.</summary>
        public ModelInstanceDefinition Definition(long index)
        {
            ModelInstanceDefinition cached;
            if (_done.TryGetValue(index, out cached)) return cached;
            if (!Preflight(index)) return null;

            DefinitionPlan plan = Plan(index);
            if (plan == null) return null;
            if (!_visiting.Add(index))
            {
                Note("definition " + index + " is nested inside itself; the row is skipped");
                return null;
            }

            try
            {
                var objects = new List<ModelObject>();
                for (int i = 0; i < plan.Parts.Count; i++)
                    BuildPart(objects, plan, plan.Parts[i]);

                bool nestedInvalid = false;
                long[] nested;
                List<Transform> nestedTransforms;
                if (InstanceBuild.ReadRows(_frame, plan.NestedPrefix, _scale,
                                           out nested, out nestedTransforms, _note))
                {
                    for (int row = 0; row < nested.Length; row++)
                    {
                        if (IsBlocked(index, row)) continue;
                        long childIndex = nested[row];
                        ModelInstanceDefinition child = Definition(childIndex);
                        if (child == null) continue;
                        if (_invalidDefinitions.Contains(childIndex)) nestedInvalid = true;
                        var nestedGoo = new GH_InstanceReference(new InstanceReferenceGeometry(
                            ReferenceId(childIndex), nestedTransforms[row]));
                        nestedGoo.InstanceDefinition = child;
                        AddObject(objects, nestedGoo, "definition " + index + " nested block",
                            index, -1, row, true);
                    }
                }

                if (objects.Count == 0 && plan.PartCount <= 1)
                {
                    Note("definition " + index + " is empty; skipped");
                    return null;
                }

                string from = plan.Name;
                var definitionAttributes = new ModelInstanceDefinition.Attributes();
                definitionAttributes.Objects = objects;
                definitionAttributes.Name = string.IsNullOrEmpty(from)
                    ? DefinitionIdentity.Prefix + ContentHash(index)
                    : from;
                var definition = new ModelInstanceDefinition(definitionAttributes);
                if (!definition.IsValid)
                {
                    // Raw bad geometry was already warned at its leaf. Keep an
                    // otherwise rejected definition in the graph and warn once
                    // for the definition itself when no child explained it.
                    if (!_invalidDefinitions.Contains(index) && !nestedInvalid)
                        Warn("Block definition \"" + definitionAttributes.Name + "\" (index "
                            + index + ") is not valid in Rhino and was carried through "
                            + "unchanged: " + CarriedGeometry.WhyInvalid(definition));
                    _invalidDefinitions.Add(index);
                }

                _done[index] = definition;
                InstanceBuild.RegisterDefinition(definition, index);
                return definition;
            }
            catch (FrameException ex)
            {
                Note("definition " + index + " could not be built: " + ex.Message);
                return null;
            }
            finally
            {
                _visiting.Remove(index);
            }
        }

        private void BuildPart(List<ModelObject> objects, DefinitionPlan plan, PartPlan part)
        {
            string prefix = part.Prefix;
            string label = plan.PartCount > 1
                ? "definition " + plan.Index + " part " + part.Part
                : "definition " + plan.Index;
            string blockName = string.IsNullOrEmpty(plan.Name)
                ? DefinitionIdentity.Prefix + plan.Index
                : plan.Name;
            string owner = plan.PartCount > 1
                ? "Block definition \"" + blockName + "\" (index " + plan.Index
                    + ", part " + part.Part + ") "
                : "Block definition \"" + blockName + "\" (index " + plan.Index + ") ";
            long? partFilter = part.Part >= 0 ? (long?)part.Part : null;
            int ordinal = 0;

            Conversion.MeshGroup group = Conversion.SelectMeshGroup(_frame, prefix);
            Mesh mesh = Conversion.MeshFromSections(_frame, _scale, prefix);
            if (mesh != null && mesh.Vertices.Count > 0)
            {
                string attributeGroup = group != null && group.Kind == "subd" ? "subd" : "mesh";
                AttributeStore.Attach(mesh, attributeGroup, PartDescriptors(plan, part),
                                      _frame.Sections, plan.Index, _note, partFilter);
                GH_Mesh meshGoo = CarriedGeometry.Mesh(mesh, owner + "mesh", _warning);
                AddObject(objects, meshGoo, label + " mesh", plan.Index,
                    part.Part, ordinal++);
            }

            var curves = Conversion.CurvesFromSections(_frame, _scale, prefix);
            if (curves.Count > 0)
            {
                Section countsSection = _frame.Find(prefix + "crv.counts");
                uint[] counts = countsSection != null ? countsSection.ToU32() : null;
                AttributeStore.AttachCurves(curves, counts, PartDescriptors(plan, part),
                                            _frame.Sections, plan.Index, _note, partFilter);
                foreach (Curve curve in curves)
                {
                    var curveGoo = new GH_Curve(curve);
                    AddObject(objects, curveGoo, label + " curve", plan.Index,
                        part.Part, ordinal++);
                }
            }

            PointCloud cloud = Conversion.PointCloudFromSections(_frame, _scale, prefix);
            if (cloud != null)
            {
                AttributeStore.Attach(cloud, "pts", PartDescriptors(plan, part),
                                      _frame.Sections, plan.Index, _note, partFilter);
                var cloudGoo = new GH_PointCloud(cloud);
                AddObject(objects, cloudGoo, label + " point cloud", plan.Index,
                    part.Part, ordinal++);
            }
        }

        private bool AddObject(List<ModelObject> objects, IGH_Goo goo, string label,
                               long definitionIndex, int partKey = -1, int ordinal = 0,
                               bool placement = false)
        {
            ModelObject modelObject = ModelObject.Cast(goo);
            if (modelObject == null)
            {
                Note("a " + label + " object has no model form and was skipped");
                return false;
            }
            if (!modelObject.IsValid)
            {
                // Keep invalid geometry in the graph and warn instead of
                // silently shrinking the block definition. Invalid meshes were
                // already reported with their detailed reason by
                // CarriedGeometry.Mesh.
                if (!(goo is GH_Mesh))
                    Warn(label + " is not valid in Rhino and was carried through unchanged: "
                        + CarriedGeometry.WhyInvalid(goo));
                _invalidDefinitions.Add(definitionIndex);
            }
            if (_metadata != null)
            {
                string attachment;
                if (placement)
                {
                    attachment = _metadata.DefinitionPlacementAttachment(
                        definitionIndex, ordinal);
                }
                else
                {
                    attachment = _metadata.DefinitionAttachment(
                        definitionIndex, partKey < 0 ? 0 : partKey, ordinal);
                }
                IGH_Goo annotated = StageObjectCarrier.EnsureModel(modelObject, attachment, _scale);
                if (annotated is ModelObject) modelObject = (ModelObject)annotated;
            }
            objects.Add(modelObject);
            return true;
        }

        /// <summary>Block out-of-table references and cycles before building.</summary>
        internal bool Preflight(long index)
        {
            bool known;
            if (_preflighted.TryGetValue(index, out known)) return known;
            if (!_preflightVisiting.Add(index)) return false;

            bool ok = false;
            try
            {
                DefinitionPlan plan = Plan(index);
                if (plan == null) return false;

                long[] nested;
                List<Transform> nestedTransforms;
                if (InstanceBuild.ReadRows(_frame, plan.NestedPrefix, _scale,
                                           out nested, out nestedTransforms, _note))
                {
                    for (int row = 0; row < nested.Length; row++)
                    {
                        long child = nested[row];
                        if (!_planner.Knows(child))
                        {
                            Note("definition " + index + " row " + row
                                + " references definition " + child
                                + ", which the frame does not carry; the row is skipped");
                            Block(index, row);
                            continue;
                        }
                        if (_preflightVisiting.Contains(child))
                        {
                            Note("definition " + index + " nests definition " + child
                                + " inside itself; the row is skipped");
                            Block(index, row);
                            continue;
                        }
                        if (!Preflight(child)) Block(index, row);
                    }
                }
                ok = true;
                return true;
            }
            finally
            {
                _preflightVisiting.Remove(index);
                _preflighted[index] = ok;
            }
        }

        private static string EdgeKey(long index, int row)
        {
            return index.ToString(CultureInfo.InvariantCulture) + ":"
                + row.ToString(CultureInfo.InvariantCulture);
        }

        private void Block(long index, int row)
        {
            _blockedEdges.Add(EdgeKey(index, row));
        }

        private bool IsBlocked(long index, int row)
        {
            return _blockedEdges.Contains(EdgeKey(index, row));
        }

        private List<Dictionary<string, object>> PartDescriptors(DefinitionPlan plan, PartPlan part)
        {
            var result = new List<Dictionary<string, object>>();
            if (_attributes == null) return result;
            foreach (Dictionary<string, object> descriptor in _attributes)
            {
                if (descriptor == null || _badDescriptors.Contains(descriptor)) continue;
                long definition;
                if (!DefinitionIdentity.DescriptorDefinition(descriptor, out definition)
                    || definition != plan.Index) continue;
                long descriptorPart;
                bool hasPart;
                if (!DescriptorPart(descriptor, out descriptorPart, out hasPart)) continue;
                if (plan.PartCount == 1)
                {
                    if (hasPart) continue;
                }
                else if (!hasPart || descriptorPart != part.Part) continue;
                result.Add(descriptor);
            }
            return result;
        }

        /// <summary>Reject a descriptor that names a definition or bad section
        /// once; the definition still builds without it.</summary>
        private void ValidateDescriptors()
        {
            if (_attributes == null) return;
            foreach (Dictionary<string, object> descriptor in _attributes)
            {
                if (descriptor == null)
                {
                    Note("attribute descriptor is null; skipped");
                    continue;
                }
                string label = "attribute " + (Json.GetString(descriptor, "name") ?? "(unnamed)");

                bool hasDefinition;
                object rawDefinition;
                hasDefinition = descriptor.TryGetValue("definition", out rawDefinition)
                    && rawDefinition != null;
                long definition = -1;
                long part = -1;
                bool hasPart;
                object rawPart;
                hasPart = descriptor.TryGetValue("part", out rawPart) && rawPart != null;

                if (!hasDefinition)
                {
                    if (hasPart)
                    {
                        Note(label + " has a part but no definition; skipped");
                        _badDescriptors.Add(descriptor);
                        continue;
                    }
                    string baseSection = Json.GetString(descriptor, "section");
                    object baseOffsets;
                    string offsetsName = descriptor.TryGetValue("offsets", out baseOffsets)
                        && baseOffsets != null ? baseOffsets as string : null;
                    if ((baseSection != null
                            && baseSection.StartsWith("idef.", StringComparison.Ordinal))
                        || (offsetsName != null
                            && offsetsName.StartsWith("idef.", StringComparison.Ordinal)))
                    {
                        Note(label + " names a definition section without a definition index; skipped");
                        _badDescriptors.Add(descriptor);
                    }
                    continue;
                }
                if (!DefinitionTable.TryInteger(rawDefinition, out definition) || definition < 0)
                {
                    Note(label + " has a definition that is not a non-negative integer; skipped");
                    _badDescriptors.Add(descriptor);
                    continue;
                }
                DefinitionTable.Entry entry;
                if (!_planner.TryGetEntry(definition, out entry))
                {
                    Note(label + " names definition " + definition
                        + " outside the definitions table; skipped");
                    _badDescriptors.Add(descriptor);
                    continue;
                }

                if (hasPart)
                {
                    if (!DefinitionTable.TryInteger(rawPart, out part) || part < 0)
                    {
                        Note(label + " has a part that is not a non-negative integer; skipped");
                        _badDescriptors.Add(descriptor);
                        continue;
                    }
                }
                if (entry.Parts == 1)
                {
                    if (hasPart)
                    {
                        Note(label + " names part " + part
                            + " on single-part definition " + definition + "; skipped");
                        _badDescriptors.Add(descriptor);
                        continue;
                    }
                }
                else
                {
                    if (!hasPart)
                    {
                        Note(label + " on multi-part definition " + definition
                            + " has no part; skipped");
                        _badDescriptors.Add(descriptor);
                        continue;
                    }
                    if (part >= entry.Parts)
                    {
                        Note(label + " names part " + part + " outside 0.."
                            + (entry.Parts - 1) + " of definition " + definition
                            + "; skipped");
                        _badDescriptors.Add(descriptor);
                        continue;
                    }
                }

                long expectedPart = hasPart ? part : -1;
                string sectionName = Json.GetString(descriptor, "section");
                if (!DefinitionTable.SectionMatches(sectionName, definition, expectedPart))
                {
                    Note(label + " section does not match definition " + definition
                        + (expectedPart >= 0 ? " part " + expectedPart : "")
                        + "; skipped");
                    _badDescriptors.Add(descriptor);
                    continue;
                }
                object rawOffsets;
                if (descriptor.TryGetValue("offsets", out rawOffsets) && rawOffsets != null)
                {
                    string offsets = rawOffsets as string;
                    if (offsets == null
                        || !DefinitionTable.SectionMatches(offsets, definition, expectedPart))
                    {
                        Note(label + " offsets section does not match definition " + definition
                            + (expectedPart >= 0 ? " part " + expectedPart : "")
                            + "; skipped");
                        _badDescriptors.Add(descriptor);
                    }
                }
            }
        }

        private static bool DescriptorPart(Dictionary<string, object> descriptor,
                                           out long part, out bool hasPart)
        {
            part = -1;
            hasPart = false;
            object raw;
            if (!descriptor.TryGetValue("part", out raw) || raw == null) return true;
            hasPart = true;
            return DefinitionTable.TryInteger(raw, out part) && part >= 0;
        }

        /// <summary>The cached content hash; DefinitionIdentity owns the hash body.</summary>
        internal string ContentHash(long index)
        {
            string cached;
            if (_contentHashes.TryGetValue(index, out cached)) return cached;
            if (!_hashing.Add(index)) return "cycle";

            try
            {
                DefinitionTable.Entry entry;
                int parts = _planner.TryGetEntry(index, out entry) ? entry.Parts : 1;
                string hash = DefinitionIdentity.ContentHash(
                    _frame, index, parts, _attributes, _scale, ContentHash);
                _contentHashes[index] = hash;
                return hash;
            }
            finally
            {
                _hashing.Remove(index);
            }
        }

        private void Note(string message)
        {
            if (_note == null || string.IsNullOrEmpty(message)) return;
            if (_reported.Add(message)) _note(message);
        }

        private void Warn(string message)
        {
            if (_warning == null || string.IsNullOrEmpty(message)) return;
            if (_reported.Add(message)) _warning(message);
        }
    }
}
