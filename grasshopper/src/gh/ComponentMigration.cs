// Parameter migration for Grasshopper documents saved by older builds.
//
// Grasshopper reads a component's parameters by name only after its current
// declarations exist: classic components restore saved parameter chunks by
// index, so a missing declared parameter would otherwise either be absent or
// carry another parameter's saved value. The base below aligns the current
// declarations with the archive before deserialization, then reconciles any
// declared parameter or output the document did not contain. Existing saved
// parameters keep their instance IDs, data and wires; a newly added declaration
// comes from a fresh declaration instance, with its default persistent data.
//
// Components whose parameter list is user state (Param hides unused inputs)
// reconcile only the fixed prefix and keep their saved optional list.

using System;
using System.Collections.Generic;
using GH_IO.Serialization;
using Grasshopper.Kernel;

namespace Stageloom
{
    /// <summary>Base for Stageloom components whose current parameter
    /// declarations are the schema used to upgrade older saved documents.</summary>
    public abstract class MigratingComponentBase : GH_Component
    {
        protected MigratingComponentBase(string name, string nickname, string description,
                                         string category, string subCategory)
            : base(name, nickname, description, category, subCategory)
        {
        }

        public override bool Read(GH_IReader reader)
        {
            ComponentParameterMigration.AlignToArchive(this, reader);
            bool ok = base.Read(reader);
            if (ok) ReconcileLoadedParameters();
            return ok;
        }

        /// <summary>Add declarations missing from the loaded document. The
        /// default reconciles every current input and output; a component with
        /// dynamic user-visible parameters overrides this to reconcile only its
        /// fixed declarations.</summary>
        protected virtual void ReconcileLoadedParameters()
        {
            GH_Component schema = ComponentParameterMigration.CreateSchema(this);
            if (schema == null) return;
            ComponentParameterMigration.Reconcile(this, schema, -1, -1);
        }
    }

    internal static class ComponentParameterMigration
    {
        /// <summary>A fresh instance of the component's current declaration.
        /// Components are cheap value objects with parameterless constructors;
        /// this keeps declarations in the Register methods, never duplicated
        /// in a migration table.</summary>
        internal static GH_Component CreateSchema(GH_Component owner)
        {
            return Activator.CreateInstance(owner.GetType()) as GH_Component;
        }

        /// <summary>Before base.Read, make each current parameter list match
        /// the saved archive's names. Classic component archives store
        /// param_input/param_output chunks by index; variable components store
        /// one ParameterData chunk read by Grasshopper itself, so they are left
        /// alone here and reconciled after Read.</summary>
        internal static void AlignToArchive(GH_Component owner, GH_IReader reader)
        {
            if (owner == null || reader == null) return;
            if (reader.FindChunk("ParameterData") != null) return;
            AlignSide(owner, true, ReadSavedNames(reader, "param_input"));
            AlignSide(owner, false, ReadSavedNames(reader, "param_output"));
        }

        private static List<string> ReadSavedNames(GH_IReader reader, string chunkName)
        {
            var names = new List<string>();
            var seen = new HashSet<string>(StringComparer.Ordinal);
            for (int index = 0; ; index++)
            {
                GH_IReader chunk = reader.FindChunk(chunkName, index);
                if (chunk == null) break;
                if (!chunk.ItemExists("Name")) return null;
                string name = chunk.GetString("Name");
                if (string.IsNullOrEmpty(name) || !seen.Add(name)) return null;
                names.Add(name);
            }
            return names;
        }

        private static void AlignSide(GH_Component owner, bool input, List<string> savedNames)
        {
            if (savedNames == null) return;
            GH_ComponentParamServer parameters = owner.Params;
            List<IGH_Param> current = input ? parameters.Input : parameters.Output;
            var currentNames = new List<string>(current.Count);
            var byName = new Dictionary<string, IGH_Param>(StringComparer.Ordinal);
            foreach (IGH_Param param in current)
            {
                if (param == null || string.IsNullOrEmpty(param.Name) || byName.ContainsKey(param.Name))
                    return;
                currentNames.Add(param.Name);
                byName[param.Name] = param;
            }
            foreach (string name in savedNames)
                if (!byName.ContainsKey(name)) return;

            var savedSet = new HashSet<string>(savedNames, StringComparer.Ordinal);
            var currentInSavedOrder = new List<string>();
            foreach (string name in currentNames)
                if (savedSet.Contains(name)) currentInSavedOrder.Add(name);

            if (SequenceEqual(currentInSavedOrder, savedNames))
            {
                // The saved parameters already appear in archive order among
                // the current declarations; only undeclared extra parameters
                // (new declarations the document never had) are removed so
                // base.Read binds every saved chunk to its own parameter.
                for (int i = current.Count - 1; i >= 0; i--)
                {
                    IGH_Param param = current[i];
                    if (savedSet.Contains(param.Name)) continue;
                    if (!Unregister(parameters, input, param)) return;
                }
                return;
            }

            // A reordered archive needs a full detach and re-register in saved
            // order. The parameters are the fresh constructor declarations, so
            // there is no saved state to lose here; base.Read fills them next.
            var snapshot = new List<IGH_Param>(current);
            for (int i = snapshot.Count - 1; i >= 0; i--)
                if (!Unregister(parameters, input, snapshot[i])) return;
            for (int i = 0; i < savedNames.Count; i++)
                if (!Register(parameters, input, byName[savedNames[i]], i)) return;
        }

        private static bool SequenceEqual(List<string> a, List<string> b)
        {
            if (a.Count != b.Count) return false;
            for (int i = 0; i < a.Count; i++)
                if (!string.Equals(a[i], b[i], StringComparison.Ordinal)) return false;
            return true;
        }

        private static bool Unregister(GH_ComponentParamServer parameters, bool input, IGH_Param param)
        {
            return input
                ? parameters.UnregisterInputParameter(param, false)
                : parameters.UnregisterOutputParameter(param, false);
        }

        private static bool Register(GH_ComponentParamServer parameters, bool input,
                                     IGH_Param param, int index)
        {
            return input
                ? parameters.RegisterInputParam(param, index)
                : parameters.RegisterOutputParam(param, index);
        }

        /// <summary>Add current declarations that the loaded parameter list
        /// does not contain. maxInputs/maxOutputs cap the declarations
        /// considered (-1 means all), which lets a dynamic component reconcile
        /// only its fixed prefix.</summary>
        internal static void Reconcile(GH_Component target, GH_Component schema,
                                       int maxInputs, int maxOutputs)
        {
            bool changed = ReconcileSide(target, schema, true, maxInputs);
            changed |= ReconcileSide(target, schema, false, maxOutputs);
            if (changed) target.Params.OnParametersChanged();
        }

        private static bool ReconcileSide(GH_Component target, GH_Component schema,
                                          bool input, int limit)
        {
            var declared = new List<IGH_Param>(
                input ? schema.Params.Input : schema.Params.Output);
            if (limit >= 0 && declared.Count > limit)
                declared.RemoveRange(limit, declared.Count - limit);
            if (declared.Count == 0) return false;

            var declaredNames = new HashSet<string>(StringComparer.Ordinal);
            foreach (IGH_Param param in declared)
                if (param != null) declaredNames.Add(param.Name);

            GH_ComponentParamServer parameters = target.Params;
            List<IGH_Param> loaded = input ? parameters.Input : parameters.Output;
            var present = new HashSet<string>(StringComparer.Ordinal);
            foreach (IGH_Param param in loaded)
                if (param != null) present.Add(param.Name);

            bool changed = false;
            for (int i = 0; i < declared.Count; i++)
            {
                IGH_Param declaration = declared[i];
                if (declaration == null || present.Contains(declaration.Name)) continue;
                int index = InsertionIndex(loaded, declared, i, declaredNames);
                if (!Register(parameters, input, declaration, index)) continue;
                present.Add(declaration.Name);
                changed = true;
            }
            return changed;
        }

        private static int InsertionIndex(List<IGH_Param> loaded, List<IGH_Param> declared,
                                          int declaredIndex, HashSet<string> declaredNames)
        {
            for (int i = declaredIndex + 1; i < declared.Count; i++)
            {
                IGH_Param later = declared[i];
                if (later == null) continue;
                int existing = IndexOfName(loaded, later.Name);
                if (existing >= 0) return existing;
            }
            int lastDeclared = -1;
            for (int i = 0; i < loaded.Count; i++)
                if (declaredNames.Contains(loaded[i].Name)) lastDeclared = i;
            return lastDeclared + 1;
        }

        private static int IndexOfName(List<IGH_Param> parameters, string name)
        {
            for (int i = 0; i < parameters.Count; i++)
                if (string.Equals(parameters[i].Name, name, StringComparison.Ordinal))
                    return i;
            return -1;
        }
    }
}
