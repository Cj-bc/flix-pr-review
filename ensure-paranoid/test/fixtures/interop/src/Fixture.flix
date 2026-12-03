mod Fixture {
    import java.lang.System

    pub def nanos(): Int64 \ IO = System.nanoTime()
}
