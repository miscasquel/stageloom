// Test-only hook for ParamComponent, compiled only into the component suite
// (the link suite does not compile the component sources).

namespace Stageloom
{
    public partial class ParamComponent
    {
        internal void MarkLoaded()
        {
            _loaded = true;
        }
    }
}
